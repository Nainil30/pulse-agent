"""HTTP surface: REST API + Server-Sent Events + the web dashboard.

Run:  uvicorn pulse.server:app --port 8000      then open http://localhost:8000
Interactive API docs: http://localhost:8000/docs
"""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import build_agent
from .config import ROOT
from .dreaming import dream
from .memory import AGENT_NS, memory_snapshot, user_ns
from .runtime import RunRejected, Runtime
from .scheduler import Scheduler, next_run
from .services import init_services

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("pulse")
WEB = ROOT / "web"


class State:
    rt: Runtime
    sched: Scheduler


st = State()


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = init_services()
    st.rt = Runtime(s)
    st.sched = Scheduler(st.rt)
    st.sched.ensure_defaults()
    recovered = st.rt.recover()
    if recovered:
        log.info("Durable execution: recovered %d interrupted run(s): %s", len(recovered), recovered)
    st.rt.start()
    if s.settings.enable_scheduler:
        st.sched.start()
    log.info("Pulse Agent up. LLM provider=%s", s.settings.llm_provider)
    yield
    await st.sched.stop()
    await st.rt.stop()


app = FastAPI(title="Pulse Agent", version="1.0.0", lifespan=lifespan,
              description="A persistent, always-on AI agent for supply-chain risk (LangGraph + LangChain v1).")
app.mount("/static", StaticFiles(directory=WEB), name="static")


def _s():
    return st.rt.s


# ----------------------------------------------------------------- models
class NewThread(BaseModel):
    title: str = "New conversation"
    user_id: str | None = None


class NewRun(BaseModel):
    message: str
    user_id: str | None = None
    multitask: Literal["enqueue", "reject", "interrupt"] = "enqueue"
    background: bool = False


class Decision(BaseModel):
    decisions: dict[str, dict] = Field(..., description='{interrupt_id: {"type": "approve"} | {"type":"reject","message":"..."}}')


class NewSchedule(BaseModel):
    name: str
    spec: str = Field(..., examples=["every:30m", "daily:08:00", "at:2026-12-13T09:00:00+00:00"])
    prompt: str
    thread_id: str | None = None
    user_id: str | None = None


class SupplierWebhook(BaseModel):
    po: str = Field(..., examples=["PO-1001"])
    delay_days: int = 5


# ----------------------------------------------------------------- pages
@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB / "index.html")


@app.get("/api/health")
def health():
    return {"ok": True, "provider": _s().settings.llm_provider}


# ----------------------------------------------------------------- dashboard state
@app.get("/api/state")
def state():
    s = _s()
    risks = [r.as_dict() for r in s.world.scan(30)]
    return {
        "sim_day": s.world.day,
        "provider": s.settings.llm_provider,
        "user": s.settings.default_user,
        "kill_switch": s.db.get_kv("kill_switch", "off"),
        "risks": risks,
        "goal": memory_snapshot(s.store, s.settings.default_user)["goal"],
        "goal_history": s.db.q("SELECT sim_day, at_risk_parts, line_down_parts, created_at FROM goal_metrics ORDER BY id DESC LIMIT 30")[::-1],
        "counts": s.db.one("SELECT SUM(status='queued') queued, SUM(status='running') running, "
                           "SUM(status='awaiting_approval') awaiting FROM runs"),
        "model_calls_last_hour": s.db.model_calls_last_hour(),
        "model_calls_cap": s.settings.model_calls_per_hour,
        "last_event_id": (s.db.one("SELECT MAX(id) AS m FROM events") or {}).get("m") or 0,
    }


# ----------------------------------------------------------------- threads & runs
@app.get("/api/threads")
def threads():
    return _s().db.q("SELECT t.*, (SELECT MAX(id) FROM events e WHERE e.thread_id=t.id) AS last_event "
                     "FROM threads t ORDER BY last_event DESC NULLS LAST, created_at DESC")


@app.post("/api/threads")
def create_thread(body: NewThread):
    return st.rt.create_thread(body.title, body.user_id or _s().settings.default_user)


@app.get("/api/threads/{thread_id}/messages")
def messages(thread_id: str):
    return {"messages": st.rt.thread_messages(thread_id), "interrupts": st.rt.pending_interrupts(thread_id)}


@app.post("/api/threads/{thread_id}/runs")
def create_run(thread_id: str, body: NewRun):
    try:
        return st.rt.submit(thread_id, body.message, kind="background" if body.background else "interactive",
                            user_id=body.user_id, multitask=body.multitask)
    except RunRejected as e:
        raise HTTPException(409, str(e))


@app.get("/api/runs")
def runs(limit: int = 50):
    return _s().db.q("SELECT r.*, t.title FROM runs r LEFT JOIN threads t ON t.id=r.thread_id ORDER BY r.created_at DESC LIMIT ?", (limit,))


@app.post("/api/runs/{run_id}/cancel")
def cancel_run(run_id: str):
    st.rt.cancel(run_id, "cancelled by user")
    return {"ok": True}


@app.get("/api/runs/{run_id}/trace")
def trace(run_id: str):
    """Trajectory view: every model call, tool call, policy decision of one run, in order."""
    rows = _s().db.q("SELECT * FROM audit WHERE run_id=? ORDER BY id", (run_id,))
    for r in rows:
        r["detail"] = json.loads(r["detail"] or "null")
    return rows


# ----------------------------------------------------------------- streaming (rejoinable)
@app.get("/api/stream")
async def stream(request: Request, thread_id: str | None = None, after: int = 0):
    """SSE. Events are read from the DB, so a client can drop and reconnect with
    `after=<last id>` (or the Last-Event-ID header) and miss nothing."""
    last = int(request.headers.get("last-event-id", after) or 0)
    db = _s().db

    async def gen():
        nonlocal last
        yield "retry: 2000\n\n"
        idle = 0
        while not await request.is_disconnected():
            if thread_id:
                rows = db.q("SELECT * FROM events WHERE thread_id=? AND id>? ORDER BY id LIMIT 200", (thread_id, last))
            else:
                rows = db.q("SELECT * FROM events WHERE id>? ORDER BY id LIMIT 200", (last,))
            for r in rows:
                last = r["id"]
                payload = {"id": r["id"], "thread_id": r["thread_id"], "run_id": r["run_id"], "type": r["type"],
                           "data": json.loads(r["data"] or "null"), "at": r["created_at"]}
                yield f"id: {r['id']}\ndata: {json.dumps(payload)}\n\n"
            idle = 0 if rows else idle + 1
            if idle and idle % 60 == 0:
                yield ": keep-alive\n\n"
            await asyncio.sleep(0.25)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.get("/api/events")
def events(after: int = 0, thread_id: str | None = None, limit: int = 200):
    db = _s().db
    if thread_id:
        rows = db.q("SELECT * FROM events WHERE thread_id=? AND id>? ORDER BY id LIMIT ?", (thread_id, after, limit))
    else:
        rows = db.q("SELECT * FROM events WHERE id>? ORDER BY id LIMIT ?", (after, limit))
    for r in rows:
        r["data"] = json.loads(r["data"] or "null")
    return rows


# ----------------------------------------------------------------- approvals (human in the loop)
@app.get("/api/approvals")
def approvals():
    return st.rt.approvals()


@app.post("/api/approvals/{thread_id}")
def decide(thread_id: str, body: Decision):
    try:
        return st.rt.decide(thread_id, body.decisions)
    except RunRejected as e:
        raise HTTPException(409, str(e))


# ----------------------------------------------------------------- memory
@app.get("/api/memory")
def memory(user_id: str | None = None):
    return memory_snapshot(_s().store, user_id or _s().settings.default_user)


@app.delete("/api/memory/{scope}/{key}")
def forget(scope: Literal["user", "agent"], key: str, user_id: str | None = None):
    ns = user_ns(user_id or _s().settings.default_user) if scope == "user" else AGENT_NS
    _s().store.delete(ns, key)
    return {"ok": True}


@app.post("/api/dream")
def dream_now():
    return dream(_s())


# ----------------------------------------------------------------- schedules
@app.get("/api/schedules")
def schedules():
    return _s().db.q("SELECT * FROM schedules ORDER BY active DESC, next_run_at")


@app.post("/api/schedules")
def create_schedule(body: NewSchedule):
    try:
        next_run(body.spec, datetime.now(timezone.utc))
    except Exception as e:
        raise HTTPException(400, f"Bad spec: {e}")
    return st.sched.create(body.name, body.spec, body.prompt, body.thread_id, body.user_id or _s().settings.default_user)


@app.post("/api/schedules/{sid}/run")
def run_schedule(sid: str):
    sch = _s().db.one("SELECT * FROM schedules WHERE id=?", (sid,))
    if not sch:
        raise HTTPException(404, "no such schedule")
    return st.sched.fire(sch)


@app.post("/api/schedules/{sid}/toggle")
def toggle_schedule(sid: str):
    _s().db.x("UPDATE schedules SET active = 1 - active WHERE id=?", (sid,))
    return _s().db.one("SELECT * FROM schedules WHERE id=?", (sid,))


# ----------------------------------------------------------------- world + external events
@app.get("/api/world")
def world():
    w = _s().world
    return {"sim_day": w.day, "parts": w.parts(), "pos": w.open_pos(), "suppliers": w.suppliers()}


def _dispatch_notice(notice: dict) -> dict:
    """An external event becomes a webhook-run on the supplier inbox thread."""
    s = _s()
    s.db.audit(None, "th_supplier_inbox", "system", "supplier_delay", notice)
    try:
        run = st.rt.submit("th_supplier_inbox", f"Supplier notice: {notice['text']} Assess the impact on {notice['part_id']}.",
                           kind="webhook")
        return {"notice": notice, "run_id": run["id"]}
    except RunRejected as e:
        return {"notice": notice, "skipped": str(e)}


@app.post("/api/world/advance")
def advance(days: int = 1):
    out = []
    for _ in range(max(1, min(days, 14))):
        out += [_dispatch_notice(n) for n in _s().world.advance_day()]
    return {"sim_day": _s().world.day, "events": out}


@app.post("/api/world/reset")
def reset_world():
    _s().world.reset()
    return {"sim_day": _s().world.day}


@app.post("/api/webhooks/supplier")
def supplier_webhook(body: SupplierWebhook):
    notice = _s().world.inject_delay(body.po, body.delay_days)
    if not notice:
        raise HTTPException(404, f"Unknown PO {body.po}")
    return _dispatch_notice(notice)


@app.get("/api/outbox")
def outbox():
    return _s().db.q("SELECT * FROM outbox ORDER BY id DESC")


# ----------------------------------------------------------------- governance
@app.post("/api/kill")
def kill(on: bool = True):
    return st.rt.set_kill_switch(on)


@app.get("/api/policy")
def policy():
    return _s().policy


@app.post("/api/policy/reload")
def reload_policy():
    p = _s().reload_policy()
    st.rt.agent = build_agent(_s())  # rebuild so approval rules take effect
    return p


@app.get("/api/audit")
def audit(limit: int = 100):
    rows = _s().db.q("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))
    for r in rows:
        r["detail"] = json.loads(r["detail"] or "null")
    return rows
