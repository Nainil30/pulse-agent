"""Middleware = deterministic code that wraps the agent loop.

Prompts are suggestions; middleware is enforcement. Each class here hooks a
specific point of LangChain v1's agent loop:

    MemoryPrompt   (wrap_model_call) -> inject goal + org/agent/user memory into the system prompt
    Governor       (wrap_model_call) -> kill switch + hourly spend cap (LLM gateway idea)
    AuditTrail     (wrap_model_call + wrap_tool_call) -> trace every call to the audit table + live events
    PolicyGateway  (wrap_tool_call)  -> deny-list, supplier allow-list, fee cap (tool gateway idea)

Order matters: the first middleware in the list is the OUTERMOST wrapper.
PolicyGateway sits *outside* HumanInTheLoopMiddleware, so a policy violation is
blocked before a human is even asked to approve it.
"""
from __future__ import annotations

import json
import time
from typing import Any, Callable

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse, ToolCallRequest
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langgraph.errors import GraphBubbleUp

from .memory import render_for_prompt
from .services import AgentContext, services

BASE_PROMPT = """You are Pulse, a persistent, always-on supply-chain agent for a hardware team.
You run continuously: users chat with you, schedules wake you up, and supplier events trigger you.
Work toward your GOAL across conversations, not just the current message.

How to work:
- Use tools for facts; never invent stock levels, POs or dates.
- Be concise: lead with what matters (line-down risks first), then a clear recommendation.
- Contacting a supplier has real side effects: use send_supplier_email; a human will approve it.
- When the user tells you a lasting preference or fact about themselves, call save_memory.
- When something needs re-checking later, call schedule_followup instead of asking the user to remind you.
"""


def _ctx(request) -> AgentContext | None:
    rt = getattr(request, "runtime", None)
    return getattr(rt, "context", None) if rt else None


class MemoryPrompt(AgentMiddleware):
    """Load long-term memory (3 scopes) into the system prompt before every model call."""

    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]) -> ModelResponse:
        ctx = _ctx(request)
        mem = render_for_prompt(services().store, ctx.user_id if ctx else "anonymous")
        prompt = BASE_PROMPT + ("\n\n" + mem if mem else "")
        return handler(request.override(system_message=SystemMessage(content=prompt)))


class Governor(AgentMiddleware):
    """Kill switch + hourly model-call cap. Deterministic, cheap, always on."""

    def wrap_model_call(self, request: ModelRequest, handler):
        s = services()
        if s.db.get_kv("kill_switch") == "on":
            return ModelResponse(result=[AIMessage(content="Kill switch is ON: I'm paused and won't take any action.")])
        if s.db.model_calls_last_hour() >= s.settings.model_calls_per_hour:
            ctx = _ctx(request)
            s.db.audit(ctx.run_id if ctx else None, ctx.thread_id if ctx else None, "policy", "spend_cap",
                       {"limit_per_hour": s.settings.model_calls_per_hour})
            return ModelResponse(result=[AIMessage(content="Hourly model budget reached; pausing until the cap resets.")])
        return handler(request)


class AuditTrail(AgentMiddleware):
    """Observability: every model/tool call -> audit table (trajectory view) + live event stream."""

    def wrap_model_call(self, request: ModelRequest, handler):
        s, ctx = services(), _ctx(request)
        t0 = time.perf_counter()
        resp = handler(request)
        ms = int((time.perf_counter() - t0) * 1000)
        msg = resp.result[-1] if resp.result else None
        calls = [tc["name"] for tc in getattr(msg, "tool_calls", []) or []]
        usage = getattr(msg, "usage_metadata", None) or {}
        detail = {"model": getattr(request.model, "_llm_type", type(request.model).__name__),
                  "tool_calls": calls, "tokens": usage.get("total_tokens"),
                  "text": (msg.content[:200] if msg and isinstance(msg.content, str) else None)}
        if ctx:
            s.db.audit(ctx.run_id, ctx.thread_id, "model_call", detail["model"], detail, ms)
            s.db.add_event(ctx.thread_id, ctx.run_id, "model_call", {**detail, "latency_ms": ms})
        return resp

    def wrap_tool_call(self, request: ToolCallRequest, handler):
        s, ctx = services(), _ctx(request)
        tc = request.tool_call
        if ctx:
            s.db.add_event(ctx.thread_id, ctx.run_id, "tool_start", {"name": tc["name"], "args": tc.get("args")})
        t0 = time.perf_counter()
        try:
            result = handler(request)
        except GraphBubbleUp:  # an interrupt (human approval) is not an error: it is a pause
            if ctx:
                s.db.audit(ctx.run_id, ctx.thread_id, "approval", tc["name"], {"args": tc.get("args"), "status": "requested"})
            raise
        ms = int((time.perf_counter() - t0) * 1000)
        content = getattr(result, "content", str(result))
        status = getattr(result, "status", "success")
        if ctx:
            detail = {"args": tc.get("args"), "status": status, "result": str(content)[:600]}
            s.db.audit(ctx.run_id, ctx.thread_id, "tool_call", tc["name"], detail, ms)
            s.db.add_event(ctx.thread_id, ctx.run_id, "tool_end", {"name": tc["name"], "status": status,
                                                                  "result": str(content)[:600], "latency_ms": ms})
        return result


class PolicyGateway(AgentMiddleware):
    """Tool gateway: checks org policy on EVERY tool call, before approval and execution."""

    def wrap_tool_call(self, request: ToolCallRequest, handler):
        s, ctx = services(), _ctx(request)
        pol = s.policy.get("tool_policy", {})
        tc = request.tool_call
        name, args = tc["name"], tc.get("args", {}) or {}
        reason = None
        if name in (pol.get("deny") or []):
            reason = f"Tool '{name}' is disabled by org policy."
        elif name == "send_supplier_email":
            cap = float(pol.get("max_expedite_fee_usd", 0) or 0)
            fee = float(args.get("expedite_fee_usd") or 0)
            allowed = pol.get("allowed_suppliers") or []
            if cap and fee > cap:
                reason = f"Expedite fee ${fee:,.0f} exceeds the org cap of ${cap:,.0f}. Ask a manager or lower the fee."
            elif allowed and args.get("supplier_id") not in allowed:
                reason = f"Supplier '{args.get('supplier_id')}' is not on the approved supplier list."
        if reason:
            if ctx:
                s.db.audit(ctx.run_id, ctx.thread_id, "policy", name, {"blocked": True, "reason": reason, "args": args})
                s.db.add_event(ctx.thread_id, ctx.run_id, "policy_block", {"name": name, "reason": reason})
            return ToolMessage(content=json.dumps({"error": f"BLOCKED BY POLICY: {reason}"}),
                               tool_call_id=tc["id"], name=name, status="error")
        return handler(request)
