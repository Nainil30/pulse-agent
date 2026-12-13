"""The agent's tools ("hands"). Each is a plain Python function + docstring.

The docstring IS the tool description the LLM reads, so it is written for the model.
`runtime: ToolRuntime` is injected by LangChain (the LLM never sees it) and gives
the tool access to the long-term store, the per-run context and the config.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from langchain.tools import ToolRuntime, tool

from .db import new_id
from .memory import GOAL_NS, remember, user_ns
from .services import AgentContext, services


def _j(obj) -> str:
    return json.dumps(obj, indent=1, default=str)


@tool
def scan_shortage_risks(horizon_days: int = 30) -> str:
    """Scan every part for projected stockouts in the next `horizon_days` days.
    Returns parts ordered by severity. level = line_down (stockout before a new
    order could arrive -> must expedite), at_risk, or ok."""
    w = services().world
    risks = [r.as_dict() for r in w.scan(horizon_days) if r.level != "ok"]
    return _j({"sim_day": w.day, "horizon_days": horizon_days, "flagged": risks,
               "ok_parts": len(w.parts()) - len(risks)})


@tool
def check_part(part_id: str) -> str:
    """Get stock on hand, daily demand, lead time, supplier and open purchase
    orders (POs) for one part, e.g. 'DRAM-HBM3'."""
    w = services().world
    part = w.part(part_id)
    if not part:
        return _j({"error": f"Unknown part '{part_id}'. Known: {[p['id'] for p in w.parts()]}"})
    return _j({
        "part": part,
        "supplier": w.supplier(part["supplier"]),
        "open_pos": w.open_pos(part_id),
        "risk": w.risk(part).as_dict(),
        "sim_day": w.day,
    })


@tool
def send_supplier_email(supplier_id: str, part_id: str, po_id: str, message: str,
                        expedite_fee_usd: float = 0.0, runtime: ToolRuntime[AgentContext] = None) -> str:
    """Send an email to a supplier, e.g. to request expediting a PO.
    This has real-world side effects, so a human must approve it first, and the
    org fee cap is enforced. Include the PO and part number in `message`."""
    s = services()
    w = s.world
    sup = w.supplier(supplier_id)
    if not sup:
        return _j({"error": f"Unknown supplier '{supplier_id}'"})
    thread_id = runtime.context.thread_id if runtime and runtime.context else None
    subject = f"[{po_id}] {part_id} - request from Pulse Agent"
    s.db.x(
        "INSERT INTO outbox(thread_id, to_supplier, subject, body, expedite_fee_usd, created_at) VALUES (?,?,?,?,?,?)",
        (thread_id, sup["contact"], subject, message, expedite_fee_usd, datetime.now(timezone.utc).isoformat()),
    )
    result = {"sent_to": sup["contact"], "subject": subject}
    # In the simulation, an expedite request pulls the PO in (supplier accepts).
    if "expedite" in message.lower() or expedite_fee_usd > 0:
        result["supplier_reply"] = "Accepted"
        result["po_change"] = w.expedite(part_id, days=6)
    return _j(result)


@tool
def save_memory(fact: str, runtime: ToolRuntime[AgentContext]) -> str:
    """Save a durable fact or preference about the USER (e.g. 'prefers bullet-point
    briefs', 'owns the GPU program'). It will be remembered in future conversations."""
    user_id = runtime.context.user_id
    key = remember(runtime.store, user_ns(user_id), fact, source="save_memory tool")
    return _j({"saved": fact, "scope": f"user/{user_id}", "key": key})


@tool
def schedule_followup(minutes_from_now: int, task: str, runtime: ToolRuntime[AgentContext]) -> str:
    """Schedule YOURSELF to wake up later on this same conversation and do `task`
    (e.g. 'recheck DRAM-HBM3 after supplier reply'). Use this to follow up proactively."""
    s = services()
    minutes = max(1, min(int(minutes_from_now), 60 * 24 * 14))
    at = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    sid = new_id("sch")
    ctx = runtime.context
    s.db.x(
        "INSERT INTO schedules(id, name, spec, prompt, thread_id, job, created_by, user_id, active, next_run_at) "
        "VALUES (?,?,?,?,?,?,?,?,1,?)",
        (sid, f"Follow-up: {task[:40]}", f"at:{at.isoformat(timespec='seconds')}", task,
         ctx.thread_id, "agent", "agent", ctx.user_id, at.isoformat(timespec="seconds")),
    )
    return _j({"scheduled": task, "in_minutes": minutes, "schedule_id": sid, "runs_at_utc": at.isoformat(timespec="seconds")})


@tool
def check_goal_progress(runtime: ToolRuntime[AgentContext]) -> str:
    """Measure progress toward the agent's long-running goal (from org policy)
    and record the data point so the trend can be tracked over days."""
    s = services()
    goal = runtime.store.get(GOAL_NS, "current")
    risks = s.world.scan(30)
    tier_a_line_down = [r.part_id for r in risks if r.tier == "A" and r.level == "line_down"]
    at_risk = [r.part_id for r in risks if r.level != "ok"]
    s.db.x("INSERT INTO goal_metrics(sim_day, at_risk_parts, line_down_parts, created_at) VALUES (?,?,?,datetime('now'))",
           (s.world.day, len(at_risk), len(tier_a_line_down)))
    target = goal.value.get("target", 0) if goal else 0
    return _j({
        "goal": goal.value.get("statement") if goal else None,
        "metric_value": len(tier_a_line_down), "target": target,
        "on_track": len(tier_a_line_down) <= target,
        "tier_a_line_down": tier_a_line_down, "all_flagged": at_risk, "sim_day": s.world.day,
    })


ALL_TOOLS = [scan_shortage_risks, check_part, send_supplier_email, save_memory, schedule_followup, check_goal_progress]
