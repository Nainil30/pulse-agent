"""Dreaming: a scheduled job that turns raw experience into durable learnings.

Like sleep consolidates memory, this job reads what happened since the last
"dream" (the audit trail: approvals, rejections, policy blocks, supplier delays,
which parts people asked about) and writes short learnings into AGENT memory.
Every future conversation, for every user, starts with those learnings.

Step 1 (always, deterministic): extract facts from the audit trail.
Step 2 (optional, only with a real LLM): ask the model to condense/merge them.
"""
from __future__ import annotations

import json
from collections import Counter

from .db import now_iso
from .memory import AGENT_NS, list_texts, remember


def _extract(s, since: str) -> list[str]:
    rows = s.db.q("SELECT kind, name, detail FROM audit WHERE created_at > ? ORDER BY id", (since,))
    learnings: list[str] = []
    delays: Counter = Counter()
    part_checks: Counter = Counter()
    for r in rows:
        d = json.loads(r["detail"] or "null") or {}
        if r["kind"] == "system" and r["name"] == "supplier_delay":
            delays[d.get("supplier", "?")] += 1
        elif r["kind"] == "tool_call" and r["name"] == "check_part":
            part_checks[(d.get("args") or {}).get("part_id", "?")] += 1
        elif r["kind"] == "approval" and d.get("decision") == "reject":
            args = d.get("args") or {}
            why = f" Reason given: '{d['message']}'." if d.get("message") else ""
            learnings.append(f"The user rejected an expedite email for {args.get('part_id')} "
                             f"(fee ${args.get('expedite_fee_usd', 0):,.0f}).{why} Propose cheaper options first next time.")
        elif r["kind"] == "approval" and d.get("decision") == "approve":
            args = d.get("args") or {}
            learnings.append(f"Expedite requests to {args.get('supplier_id')} for {args.get('part_id')} were approved and accepted; "
                             "this supplier responds to expedites.")
        elif r["kind"] == "policy" and d.get("blocked"):
            learnings.append(f"A {r['name']} call was blocked by policy ({d.get('reason')}). Stay within policy up front.")
    for sup, n in delays.items():
        learnings.append(f"{sup} slipped {n} PO(s) recently; add a buffer to its ETAs and check its parts first.")
    if part_checks:
        top, n = part_checks.most_common(1)[0]
        if n >= 2:
            learnings.append(f"Users frequently ask about {top}; include it in every brief.")
    # de-duplicate while keeping order
    seen, out = set(), []
    for l in learnings:
        if l not in seen:
            seen.add(l)
            out.append(l)
    return out


def _condense_with_llm(s, facts: list[str]) -> list[str]:
    if s.settings.llm_provider == "demo" or len(facts) < 3:
        return facts
    try:
        from .llm import get_model
        model = get_model(s.settings.llm_provider, s.settings.llm_model)
        existing = list_texts(s.store, AGENT_NS)
        prompt = ("You maintain the long-term memory of a supply-chain agent. Merge these NEW observations with the "
                  "EXISTING memories into at most 5 short, actionable learnings that are not already in EXISTING. "
                  "Return one learning per line, no numbering.\n\nEXISTING:\n" + "\n".join(existing) +
                  "\n\nNEW:\n" + "\n".join(facts))
        text = model.invoke(prompt).content
        lines = [l.strip("-• ").strip() for l in str(text).splitlines() if l.strip()]
        return lines[:5] or facts
    except Exception:
        return facts  # dreaming must never crash the agent


def dream(s) -> dict:
    since = s.db.get_kv("last_dream_at", "1970-01-01T00:00:00+00:00")
    facts = _condense_with_llm(s, _extract(s, since))
    keys = [remember(s.store, AGENT_NS, f, source="dreaming") for f in facts]
    at = now_iso()
    s.db.set_kv("last_dream_at", at)
    s.db.audit(None, None, "system", "dreaming", {"since": since, "learnings": facts})
    return {"since": since, "learned": facts, "keys": keys, "at": at}
