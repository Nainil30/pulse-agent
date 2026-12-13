"""Long-term memory with three scopes, stored in a LangGraph `Store`.

Checkpoints remember *a conversation* (short-term, per thread).
The Store remembers *across* conversations (long-term). We use three namespaces,
mirroring the scopes in LangChain's "persistent agents" design:

    ("org", "policies")      read-only rules for every agent        (from YAML)
    ("agent", "learnings")   what THIS agent learned, shared by all users (written by "dreaming")
    ("user", <user_id>)      one person's preferences / facts         (written by the save_memory tool)

The memory-injection middleware reads all three before every model call, so the
agent "wakes up" already knowing them -- even on a brand-new thread.
"""
from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path
from typing import Any

import yaml
from langgraph.store.base import BaseStore
from langgraph.store.sqlite import SqliteStore

ORG_NS = ("org", "policies")
AGENT_NS = ("agent", "learnings")
GOAL_NS = ("agent", "goal")


def user_ns(user_id: str) -> tuple[str, str]:
    return ("user", user_id)


def open_store(path: Path) -> SqliteStore:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    store = SqliteStore(conn)
    store.setup()
    return store


def load_policy(path: Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def seed_org_memory(store: BaseStore, policy: dict[str, Any]) -> None:
    """(Re)load org policies + the goal from YAML into the store on startup."""
    for item in store.search(ORG_NS, limit=100):
        store.delete(ORG_NS, item.key)
    for i, rule in enumerate(policy.get("org_policies", [])):
        store.put(ORG_NS, f"rule-{i:02d}", {"text": rule})
    if policy.get("goal"):
        store.put(GOAL_NS, "current", policy["goal"])


def remember(store: BaseStore, ns: tuple[str, ...], text: str, source: str) -> str:
    """Save a memory unless an identical one already exists (simple de-dup)."""
    for item in store.search(ns, limit=200):
        if item.value.get("text", "").strip().lower() == text.strip().lower():
            return item.key
    key = uuid.uuid4().hex[:8]
    store.put(ns, key, {"text": text.strip(), "source": source})
    return key


def list_texts(store: BaseStore, ns: tuple[str, ...], limit: int = 50) -> list[str]:
    return [i.value.get("text", "") for i in store.search(ns, limit=limit)]


def memory_snapshot(store: BaseStore, user_id: str) -> dict[str, Any]:
    goal = store.get(GOAL_NS, "current")
    return {
        "goal": goal.value if goal else None,
        "org": [{"key": i.key, **i.value} for i in store.search(ORG_NS, limit=100)],
        "agent": [{"key": i.key, **i.value} for i in store.search(AGENT_NS, limit=100)],
        "user": [{"key": i.key, **i.value} for i in store.search(user_ns(user_id), limit=100)],
    }


def render_for_prompt(store: BaseStore, user_id: str) -> str:
    snap = memory_snapshot(store, user_id)
    lines = []
    if snap["goal"]:
        lines.append(f"GOAL (measurable, outlives this conversation): {snap['goal']['statement']} "
                     f"[metric={snap['goal']['metric']}, target={snap['goal']['target']}]")
    if snap["org"]:
        lines.append("ORG POLICIES (read-only, must follow):")
        lines += [f"- {m['text']}" for m in snap["org"]]
    if snap["agent"]:
        lines.append("WHAT YOU HAVE LEARNED (agent memory):")
        lines += [f"- {m['text']}" for m in snap["agent"]]
    if snap["user"]:
        lines.append(f"ABOUT THE USER '{user_id}' (user memory):")
        lines += [f"- {m['text']}" for m in snap["user"]]
    return "\n".join(lines)
