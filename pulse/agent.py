"""The harness: one `create_agent` call wires model + tools + middleware + persistence.

    create_agent(...)  -> a compiled LangGraph StateGraph (model node <-> tools node loop)
    checkpointer       -> saves state after every step  => durable, resumable threads
    store              -> long-term memory across threads
    context_schema     -> who is asking / which run (user_id, thread_id, run_id)
"""
from __future__ import annotations

from langchain.agents import create_agent
from langchain.agents.middleware import HumanInTheLoopMiddleware, ModelCallLimitMiddleware, ModelFallbackMiddleware

from .llm import DemoChatModel, get_model
from .middleware import BASE_PROMPT, AuditTrail, Governor, MemoryPrompt, PolicyGateway
from .services import AgentContext, Services
from .tools import ALL_TOOLS


def build_agent(s: Services):
    cfg = s.settings
    model = get_model(cfg.llm_provider, cfg.llm_model)
    approval_tools = s.policy.get("tool_policy", {}).get("require_approval", []) or []

    middleware = [
        MemoryPrompt(),                                   # 1. who am I / what do I remember
        Governor(),                                       # 2. kill switch + spend cap
        AuditTrail(),                                     # 3. trace everything
        PolicyGateway(),                                  # 4. hard policy checks (before approval)
        HumanInTheLoopMiddleware(                         # 5. pause for a human on risky tools
            interrupt_on={t: {"allowed_decisions": ["approve", "edit", "reject"]} for t in approval_tools},
            interrupt_mode="per_call",
        ),
        ModelCallLimitMiddleware(run_limit=cfg.model_calls_per_run, exit_behavior="end"),  # 6. no runaway loops
    ]
    if cfg.llm_provider != "demo":
        # Free tiers rate-limit. Degrade gracefully to the offline model instead of failing.
        middleware.append(ModelFallbackMiddleware(DemoChatModel()))

    return create_agent(
        model,
        tools=ALL_TOOLS,
        system_prompt=BASE_PROMPT,
        middleware=middleware,
        context_schema=AgentContext,
        checkpointer=s.checkpointer,
        store=s.store,
        name="pulse",
    )
