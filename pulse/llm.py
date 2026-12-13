"""Pick the "brain": a free hosted LLM, a local LLM, or the offline demo model.

| provider | cost            | needs                          |
|----------|-----------------|--------------------------------|
| demo     | free, offline   | nothing (deterministic rules)  |
| groq     | free tier       | GROQ_API_KEY                   |
| gemini   | free tier       | GOOGLE_API_KEY                 |
| ollama   | free, local     | `ollama serve` + a pulled model|

`DemoChatModel` is a real LangChain `BaseChatModel`: it emits genuine tool calls
that flow through the exact same graph, middleware, approvals and persistence as
a real LLM. Only the "reasoning" is rule-based. That makes the whole system
demo-able on a laptop with no internet, and makes tests/evals deterministic.
"""
from __future__ import annotations

import json
import re
from typing import Any, Sequence

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

PART_ALIASES = {
    "GPU-H200": ["gpu", "h200", "accelerator"],
    "PMIC-48V": ["pmic", "power ic", "48v"],
    "DRAM-HBM3": ["hbm", "dram", "memory stack"],
    "NIC-800G": ["nic", "network card", "800g"],
    "CONN-OSFP": ["osfp", "connector"],
    "FAN-80MM": ["fan", "cooling"],
    "SSD-15TB": ["ssd", "nvme"],
    "BMC-AST": ["bmc", "baseboard"],
}


def find_part(text: str) -> str | None:
    up = text.upper()
    for pid in PART_ALIASES:
        if pid in up:
            return pid
    low = text.lower()
    for pid, aliases in PART_ALIASES.items():
        if any(a in low for a in aliases):
            return pid
    return None


def _has(text: str, *words: str) -> bool:
    return any(w in text for w in words)


def plan_for(text: str) -> list[tuple[str, dict]]:
    """Rule-based 'planner': which tools would a sensible agent call for this request?"""
    t = text.lower()
    pid = find_part(text)
    plan: list[tuple[str, dict]] = []

    if _has(t, "remember", "i prefer", "my name is", "i own", "i'm responsible", "i am responsible", "call me"):
        fact = re.sub(r"^(please\s+)?remember( that)?\s*", "", text.strip(), flags=re.I).rstrip(".")
        plan.append(("save_memory", {"fact": fact}))

    if _has(t, "expedite", "email the supplier", "email supplier", "contact the supplier", "contact supplier") and pid:
        plan.append(("check_part", {"part_id": pid}))
        fee = re.search(r"\$\s?([\d,]+)", text)
        plan.append(("send_supplier_email", {"_needs": "check_part", "part_id": pid,
                                             "fee": float(fee.group(1).replace(",", "")) if fee else 2500.0}))
    elif _has(t, "delayed by", "delay notice", "slipped", "supplier notice") and pid:
        plan.append(("check_part", {"part_id": pid}))
        plan.append(("schedule_followup", {"minutes_from_now": 60, "task": f"Re-check {pid} after the supplier delay and confirm the recovery plan."}))
    elif pid and not plan:
        plan.append(("check_part", {"part_id": pid}))

    if _has(t, "remind", "follow up", "follow-up", "check back", "check again") and not any(p[0] == "schedule_followup" for p in plan):
        m = re.search(r"(\d+)\s*(min|minute|hour|hr)", t)
        minutes = 30
        if m:
            minutes = int(m.group(1)) * (60 if m.group(2).startswith("h") else 1)
        plan.append(("schedule_followup", {"minutes_from_now": minutes, "task": text.strip()}))

    if _has(t, "pulse", "brief", "risk", "shortage", "scan", "what should i", "morning", "heartbeat", "anything urgent"):
        plan.append(("scan_shortage_risks", {"horizon_days": 30}))
    if _has(t, "goal", "on track", "progress", "pulse", "brief", "heartbeat"):
        plan.append(("check_goal_progress", {}))
    return plan


class DemoChatModel(BaseChatModel):
    """Offline, deterministic stand-in for an LLM that still produces real tool calls."""

    tool_names: list[str] = []

    @property
    def _llm_type(self) -> str:
        return "pulse-demo"

    def bind_tools(self, tools: Sequence[Any], *, tool_choice: str | None = None, **kwargs: Any):
        names = [getattr(t, "name", None) or (t.get("name") if isinstance(t, dict) else None) for t in tools]
        return self.model_copy(update={"tool_names": [n for n in names if n]})

    # ------------------------------------------------------------------
    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._respond(messages))])

    def _respond(self, messages: list[BaseMessage]) -> AIMessage:
        system = next((m.content for m in messages if isinstance(m, SystemMessage)), "")
        last_h = max((i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), default=-1)
        human = messages[last_h].content if last_h >= 0 else ""
        human = human if isinstance(human, str) else json.dumps(human)
        turn = messages[last_h + 1:]
        done = [m for m in turn if isinstance(m, ToolMessage)]
        done_names = [m.name for m in done]
        plan = [p for p in plan_for(human) if not self.tool_names or p[0] in self.tool_names]

        # A rejected approval ends the plan: respect the human decision.
        rejected = next((m for m in done if m.name == "send_supplier_email" and getattr(m, "status", "") == "error"), None)

        pending = [p for p in plan if p[0] not in done_names]
        if pending and not rejected:
            name, args = pending[0]
            if name == "send_supplier_email":
                args = self._email_args(args, done)
            return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call_{len(done)}_{name}", "type": "tool_call"}])
        return AIMessage(content=self._final_answer(human, system, done, rejected))

    @staticmethod
    def _email_args(args: dict, done: list[ToolMessage]) -> dict:
        info = {}
        for m in done:
            if m.name == "check_part":
                try:
                    info = json.loads(m.content)
                except Exception:
                    pass
        po = (info.get("open_pos") or [{}])[0].get("id", "N/A")
        sup = (info.get("supplier") or {}).get("id", "SUP-ACME")
        pid = args["part_id"]
        return {
            "supplier_id": sup, "part_id": pid, "po_id": po, "expedite_fee_usd": args["fee"],
            "message": f"Hello, please expedite PO {po} for part {pid} by ~6 days. "
                       f"We can cover an expedite fee of up to ${args['fee']:,.0f}. Please confirm the new ship date.",
        }

    # ------------------------------------------------------------------
    def _final_answer(self, human: str, system: str, done: list[ToolMessage], rejected) -> str:
        out: list[str] = []
        for m in done:
            try:
                data = json.loads(m.content)
            except Exception:
                data = {"raw": m.content}
            if m.name == "scan_shortage_risks":
                flagged = data.get("flagged", [])
                out.append(f"**Pulse - sim day {data.get('sim_day')}** ({len(flagged)} part(s) flagged, {data.get('ok_parts')} OK)")
                for r in flagged[:6]:
                    icon = "LINE-DOWN" if r["level"] == "line_down" else "at risk"
                    out.append(f"- [{icon}] {r['part_id']} ({r['name']}, Tier {r['tier']}): stockout in ~{r['stockout_day']} days; "
                               f"lead time {r['lead_time_days']}d; next PO {r['next_po']} in {r['next_po_eta']}d")
                if any(r["level"] == "line_down" for r in flagged):
                    top = next(r for r in flagged if r["level"] == "line_down")
                    out.append(f"Recommendation: expedite {top['next_po']} for {top['part_id']} (say *\"expedite {top['part_id']}\"*; I'll ask your approval before emailing).")
            elif m.name == "check_part":
                if "error" in data:
                    out.append(data["error"])
                    continue
                p, r = data["part"], data["risk"]
                out.append(f"**{p['id']}** ({p['name']}): {p['on_hand']} on hand, uses {p['daily_demand']}/day "
                           f"(~{r['days_of_cover']} days of cover), lead time {p['lead_time_days']}d, supplier {data['supplier']['name']}.")
                pos = data.get("open_pos") or []
                if pos:
                    out.append("Open POs: " + ", ".join(f"{po['id']} ({po['qty']} units, day {po['eta_day']})" for po in pos))
                out.append(f"Risk level: **{r['level']}**" + (f" - projected stockout in {r['stockout_day']} days." if r["stockout_day"] else "."))
            elif m.name == "send_supplier_email":
                if rejected is not None and "BLOCKED BY POLICY" in str(m.content):
                    out.append(f"I did **not** send the email - the policy gateway blocked it: {data.get('error', m.content)}")
                elif rejected is not None:
                    out.append(f"Understood - I did **not** send the email. ({m.content})")
                elif "error" in data:
                    out.append(f"Blocked: {data['error']}")
                else:
                    line = f"Email sent to {data.get('sent_to')} (subject: {data.get('subject')})."
                    if data.get("po_change"):
                        c = data["po_change"]
                        line += f" Supplier accepted: {c['po']} moved from day {c['old_eta_day']} to day {c['new_eta_day']}."
                    out.append(line)
            elif m.name == "save_memory":
                out.append(f"Noted - I'll remember that ({data.get('scope')}): \"{data.get('saved')}\".")
            elif m.name == "schedule_followup":
                out.append(f"I scheduled myself to follow up in {data.get('in_minutes')} min: {data.get('scheduled')}")
            elif m.name == "check_goal_progress":
                status = "ON TRACK" if data.get("on_track") else "OFF TRACK"
                out.append(f"Goal: {data.get('goal')} -> **{status}** (Tier-A line-down parts: {data.get('metric_value')}, target {data.get('target')}).")
            else:
                out.append(str(data)[:300])

        if not out:
            remembered = re.findall(r"ABOUT THE USER[^\n]*\n((?:- .*\n?)+)", system)
            intro = "Hi! I'm Pulse, your always-on supply-chain agent."
            if remembered:
                intro = "Welcome back! From earlier conversations I remember:\n" + remembered[0].strip()
            out.append(intro)
            out.append("Try: *\"give me my pulse brief\"*, *\"check HBM\"*, *\"expedite DRAM-HBM3\"*, "
                       "*\"remember that I own the GPU program\"*, *\"remind me in 5 minutes to recheck PMIC\"*.")
        if "bullet" in system.lower().split("about the user")[-1]:
            out = [o if o.startswith("-") or o.startswith("**") else f"- {o}" for o in out]
        return "\n".join(out)


def get_model(provider: str, model_name: str = "") -> BaseChatModel:
    provider = (provider or "demo").lower()
    if provider == "groq":
        from langchain_groq import ChatGroq
        return ChatGroq(model=model_name or "llama-3.3-70b-versatile", temperature=0, max_retries=2)
    if provider == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI
        return ChatGoogleGenerativeAI(model=model_name or "gemini-2.5-flash", temperature=0)
    if provider == "ollama":
        from langchain_ollama import ChatOllama
        return ChatOllama(model=model_name or "llama3.2", temperature=0)
    return DemoChatModel()
