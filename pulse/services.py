"""One place that owns every long-lived resource (dependency container).

    db          -> runtime tables (runs, events, schedules, audit ...)
    world       -> the synthetic supply chain
    store       -> long-term memory (LangGraph SqliteStore)
    checkpointer-> short-term, per-thread state (LangGraph SqliteSaver)
    policy      -> governance YAML

Tools and middleware read `services()` instead of importing globals, which keeps
tests isolated: each test builds its own Services in a temp folder.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver

from .config import Settings, settings as default_settings
from .db import AppDB
from .memory import load_policy, open_store, seed_org_memory
from .world import World


@dataclass
class AgentContext:
    """Per-run context handed to the graph (LangGraph `context_schema`)."""
    user_id: str
    thread_id: str
    run_id: str


@dataclass
class Services:
    settings: Settings
    db: AppDB
    world: World
    store: Any
    checkpointer: SqliteSaver
    policy: dict

    @classmethod
    def build(cls, cfg: Settings | None = None) -> "Services":
        cfg = cfg or default_settings
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        db = AppDB(cfg.app_db)
        world = World(cfg.world_db)
        store = open_store(cfg.store_db)
        conn = sqlite3.connect(cfg.checkpoint_db, check_same_thread=False)
        checkpointer = SqliteSaver(conn)
        checkpointer.setup()
        policy = load_policy(cfg.policy_file)
        seed_org_memory(store, policy)
        return cls(cfg, db, world, store, checkpointer, policy)

    def reload_policy(self) -> dict:
        self.policy = load_policy(self.settings.policy_file)
        seed_org_memory(self.store, self.policy)
        return self.policy


_current: Services | None = None


def init_services(cfg: Settings | None = None) -> Services:
    global _current
    _current = Services.build(cfg)
    return _current


def services() -> Services:
    if _current is None:
        return init_services()
    return _current
