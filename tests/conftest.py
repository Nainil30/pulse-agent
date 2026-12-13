import json

import pytest

from pulse.config import Settings
from pulse.runtime import Runtime
from pulse.services import init_services


@pytest.fixture
def rt(tmp_path):
    """A fresh, isolated runtime (own SQLite files) using the offline demo model."""
    cfg = Settings(data_dir=tmp_path, llm_provider="demo", enable_scheduler=False)
    s = init_services(cfg)
    return Runtime(s)


def ask(rt, thread_id, text, **kw):
    """Submit a message and process the queue synchronously. Returns the run row."""
    run = rt.submit(thread_id, text, **kw)
    rt.drain()
    return rt.s.db.one("SELECT * FROM runs WHERE id=?", (run["id"],))


def last_answer(rt, thread_id):
    msgs = [m for m in rt.thread_messages(thread_id) if m["role"] == "assistant"]
    return msgs[-1]["content"] if msgs else ""


def tools_used(rt, run_id):
    return [r["name"] for r in rt.s.db.q("SELECT name FROM audit WHERE run_id=? AND kind='tool_call' ORDER BY id", (run_id,))]


def first_interrupt_id(rt, thread_id):
    return rt.pending_interrupts(thread_id)[0]["id"]


__all__ = ["ask", "last_answer", "tools_used", "first_interrupt_id", "json"]
