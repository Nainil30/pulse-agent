"""The runtime ("hospital operations"): makes the agent always-on and durable.

Concepts (same vocabulary as LangSmith Agent Server, built from scratch here):

- Thread : a long-lived conversation. Its state lives in the LangGraph checkpointer.
- Run    : one unit of work on a thread. Runs are QUEUED in SQLite, then claimed by
           workers. Priority: interactive (0) > webhook (1) > background (2) > scheduled (3).
- One run per thread at a time. A new message while a run is active is handled by a
  "double-texting" strategy:  enqueue (default) | reject | interrupt.
- Events : everything a run does is written to the `events` table. Clients stream
           them over SSE and can disconnect / rejoin from any event id.
- Durable: if the process dies mid-run, on restart the run is re-queued and LangGraph
           resumes from the last checkpoint (not from scratch). Retries are capped.
- Human approval: a run that hits an interrupt ends as `awaiting_approval`, using no
           compute. A decision hours later starts a `resume` run from the saved state.
- Kill switch: cancels every queued and running run and pauses the scheduler.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from typing import Any

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langgraph.types import Command

from .agent import build_agent
from .db import new_id, now_iso
from .services import AgentContext, Services

log = logging.getLogger("pulse.runtime")

PRIORITY = {"interactive": 0, "resume": 0, "webhook": 1, "background": 2, "scheduled": 3, "recover": 1}
ACTIVE = ("queued", "running")


class RunRejected(Exception):
    pass


class Runtime:
    def __init__(self, s: Services):
        self.s = s
        self.agent = build_agent(s)
        self._cancel: set[str] = set()
        self._lock = threading.Lock()
        self._tasks: list[asyncio.Task] = []

    # ------------------------------------------------------------------ threads
    def create_thread(self, title: str, user_id: str, channel: str = "web", thread_id: str | None = None) -> dict:
        tid = thread_id or new_id("th")
        if not self.s.db.one("SELECT id FROM threads WHERE id=?", (tid,)):
            self.s.db.x("INSERT INTO threads(id, title, user_id, channel, created_at) VALUES (?,?,?,?,?)",
                        (tid, title, user_id, channel, now_iso()))
        return self.s.db.one("SELECT * FROM threads WHERE id=?", (tid,))

    def thread_messages(self, thread_id: str) -> list[dict]:
        state = self.agent.get_state({"configurable": {"thread_id": thread_id}})
        out = []
        for m in (state.values or {}).get("messages", []):
            if isinstance(m, HumanMessage):
                out.append({"role": "user", "content": m.content})
            elif isinstance(m, AIMessage) and m.content and not m.tool_calls:
                out.append({"role": "assistant", "content": m.content})
            elif isinstance(m, AIMessage) and m.tool_calls:
                out.append({"role": "tool_call", "content": ", ".join(tc["name"] for tc in m.tool_calls)})
            elif isinstance(m, ToolMessage):
                out.append({"role": "tool", "name": m.name, "status": getattr(m, "status", "success"), "content": str(m.content)[:400]})
        return out

    def pending_interrupts(self, thread_id: str) -> list[dict]:
        state = self.agent.get_state({"configurable": {"thread_id": thread_id}})
        return [{"id": i.id, **(i.value if isinstance(i.value, dict) else {"value": i.value})} for i in state.interrupts]

    # ------------------------------------------------------------------ runs
    def submit(self, thread_id: str, message: str | None = None, *, kind: str = "interactive",
               user_id: str | None = None, multitask: str = "enqueue", resume: Any = None) -> dict:
        db = self.s.db
        user_id = user_id or self.s.settings.default_user
        if db.get_kv("kill_switch") == "on" and kind != "resume":
            raise RunRejected("Kill switch is ON. Turn it off to start new runs.")
        thread = db.one("SELECT * FROM threads WHERE id=?", (thread_id,))
        if not thread:
            self.create_thread(message[:40] if message else "thread", user_id, thread_id=thread_id)
        active = db.q("SELECT * FROM runs WHERE thread_id=? AND status IN ('queued','running')", (thread_id,))
        if active and kind == "interactive":
            if multitask == "reject":
                raise RunRejected("A run is already active on this thread (strategy=reject).")
            if multitask == "interrupt":
                for r in active:
                    self.cancel(r["id"], reason="interrupted by a newer message")
        if kind == "interactive" and self.pending_interrupts(thread_id):
            raise RunRejected("This thread is waiting for an approval decision. Approve or reject it first.")
        payload = {"message": message} if message is not None else {}
        if resume is not None:
            payload = {"resume": resume}
        rid = new_id("run")
        db.x("INSERT INTO runs(id, thread_id, kind, priority, status, input, user_id, created_at) VALUES (?,?,?,?,?,?,?,?)",
             (rid, thread_id, kind, PRIORITY.get(kind, 2), "queued", json.dumps(payload), user_id, now_iso()))
        if message is not None:
            db.add_event(thread_id, rid, "user_message", {"content": message, "kind": kind})
        db.add_event(thread_id, rid, "run_queued", {"kind": kind, "queue_position": len(active)})
        return db.one("SELECT * FROM runs WHERE id=?", (rid,))

    def cancel(self, run_id: str, reason: str = "cancelled") -> None:
        db = self.s.db
        run = db.one("SELECT * FROM runs WHERE id=?", (run_id,))
        if not run:
            return
        if run["status"] == "queued":
            db.x("UPDATE runs SET status='cancelled', error=?, finished_at=? WHERE id=?", (reason, now_iso(), run_id))
            db.add_event(run["thread_id"], run_id, "run_cancelled", {"reason": reason})
        elif run["status"] == "running":
            with self._lock:
                self._cancel.add(run_id)

    def claim_next(self) -> dict | None:
        """Atomically pick the most urgent queued run whose thread is idle."""
        with self.s.db.tx() as c:
            row = c.execute(
                """SELECT * FROM runs WHERE status='queued'
                   AND thread_id NOT IN (SELECT thread_id FROM runs WHERE status='running')
                   ORDER BY priority, created_at LIMIT 1"""
            ).fetchone()
            if not row:
                return None
            c.execute("UPDATE runs SET status='running', attempts=attempts+1, started_at=? WHERE id=?", (now_iso(), row["id"]))
            return dict(row)

    def execute(self, run: dict) -> str:
        """Run (or resume) the agent for one run. Blocking; called from a worker thread."""
        db, rid, tid = self.s.db, run["id"], run["thread_id"]
        payload = json.loads(run["input"] or "{}")
        cfg = {"configurable": {"thread_id": tid}, "recursion_limit": 40}
        ctx = AgentContext(user_id=run["user_id"] or self.s.settings.default_user, thread_id=tid, run_id=rid)
        if "resume" in payload:
            inp: Any = Command(resume=payload["resume"])
        elif "message" in payload:
            inp = {"messages": [HumanMessage(content=payload["message"])]}
        else:
            inp = None  # recovery: continue from the last checkpoint
        db.add_event(tid, rid, "run_started", {"kind": run["kind"], "attempt": run["attempts"] + 1})
        status = "done"
        try:
            for mode, chunk in self.agent.stream(inp, cfg, context=ctx, stream_mode=["updates", "messages"]):
                if mode == "messages":
                    msg, _meta = chunk
                    if isinstance(msg, AIMessageChunk) and isinstance(msg.content, str) and msg.content:
                        db.add_event(tid, rid, "token", {"text": msg.content})
                    continue
                safe_point = False
                for node, update in (chunk or {}).items():
                    if node == "__interrupt__" or not isinstance(update, dict):
                        continue
                    for m in update.get("messages", []) or []:
                        if isinstance(m, AIMessage) and m.content and not m.tool_calls:
                            db.add_event(tid, rid, "assistant_message", {"content": m.content})
                            safe_point = True
                        elif isinstance(m, ToolMessage):
                            safe_point = True
                if safe_point and rid in self._cancel:
                    status = "cancelled"
                    break
        except Exception as e:  # noqa: BLE001 - we persist and surface every failure
            log.exception("run %s failed", rid)
            if run["attempts"] + 1 < self.s.settings.max_run_attempts:
                retry_payload = payload if "resume" in payload else {}  # message already checkpointed
                db.x("UPDATE runs SET status='queued', input=?, error=? WHERE id=?", (json.dumps(retry_payload), str(e)[:500], rid))
                db.add_event(tid, rid, "run_retry", {"error": str(e)[:300], "attempt": run["attempts"] + 1})
                return "queued"
            db.x("UPDATE runs SET status='error', error=?, finished_at=? WHERE id=?", (str(e)[:500], now_iso(), rid))
            db.add_event(tid, rid, "run_error", {"error": str(e)[:300]})
            return "error"
        finally:
            with self._lock:
                self._cancel.discard(rid)

        if status != "cancelled" and self.pending_interrupts(tid):
            status = "awaiting_approval"
            db.add_event(tid, rid, "approval_required", {"interrupts": self.pending_interrupts(tid)})
        db.x("UPDATE runs SET status=?, finished_at=? WHERE id=?", (status, now_iso(), rid))
        db.add_event(tid, rid, f"run_{status}", {})
        return status

    # ------------------------------------------------------------------ approvals
    def approvals(self) -> list[dict]:
        rows = self.s.db.q("SELECT DISTINCT r.thread_id, t.title FROM runs r JOIN threads t ON t.id=r.thread_id "
                           "WHERE r.status='awaiting_approval'")
        out = []
        for r in rows:
            items = self.pending_interrupts(r["thread_id"])
            if items:
                out.append({"thread_id": r["thread_id"], "title": r["title"], "interrupts": items})
            else:  # resolved elsewhere -> tidy up
                self.s.db.x("UPDATE runs SET status='done' WHERE thread_id=? AND status='awaiting_approval'", (r["thread_id"],))
        return out

    def decide(self, thread_id: str, decisions: dict[str, dict], user_id: str | None = None) -> dict:
        """decisions: {interrupt_id: {"type": "approve"|"reject"|"edit", ...}}"""
        pending = {i["id"]: i for i in self.pending_interrupts(thread_id)}
        if not pending:
            raise RunRejected("Nothing is waiting for approval on this thread.")
        for iid, d in decisions.items():
            item = pending.get(iid, {})
            self.s.db.audit(None, thread_id, "approval", item.get("name", "?"),
                            {"decision": d.get("type"), "message": d.get("message"), "args": item.get("args")})
        self.s.db.x("UPDATE runs SET status='done' WHERE thread_id=? AND status='awaiting_approval'", (thread_id,))
        return self.submit(thread_id, kind="resume", resume=decisions, user_id=user_id)

    # ------------------------------------------------------------------ durability
    def recover(self) -> list[str]:
        """Called on startup: anything left 'running' was interrupted by a crash."""
        recovered = []
        for run in self.s.db.q("SELECT * FROM runs WHERE status='running'"):
            if run["attempts"] < self.s.settings.max_run_attempts:
                payload = json.loads(run["input"] or "{}")
                # A message run that already checkpointed continues from the checkpoint, not from scratch.
                state = self.agent.get_state({"configurable": {"thread_id": run["thread_id"]}})
                if state.values.get("messages") and "message" in payload:
                    payload = {}
                self.s.db.x("UPDATE runs SET status='queued', input=? WHERE id=?", (json.dumps(payload), run["id"]))
                self.s.db.add_event(run["thread_id"], run["id"], "run_recovered", {"resume_from": "last checkpoint"})
                recovered.append(run["id"])
            else:
                self.s.db.x("UPDATE runs SET status='error', error='max attempts after crash' WHERE id=?", (run["id"],))
        return recovered

    # ------------------------------------------------------------------ kill switch
    def set_kill_switch(self, on: bool) -> dict:
        self.s.db.set_kv("kill_switch", "on" if on else "off")
        if on:
            for r in self.s.db.q("SELECT id FROM runs WHERE status IN ('queued','running')"):
                self.cancel(r["id"], reason="kill switch")
        self.s.db.audit(None, None, "system", "kill_switch", {"on": on})
        return {"kill_switch": "on" if on else "off"}

    # ------------------------------------------------------------------ workers
    def drain(self, max_runs: int = 50) -> int:
        """Synchronously process queued runs (used by tests and the CLI demo)."""
        n = 0
        while n < max_runs:
            run = self.claim_next()
            if not run:
                break
            self.execute(run)
            n += 1
        return n

    async def _worker(self, idx: int) -> None:
        while True:
            try:
                run = await asyncio.to_thread(self.claim_next)
                if run is None:
                    await asyncio.sleep(0.25)
                    continue
                await asyncio.to_thread(self.execute, run)
            except asyncio.CancelledError:
                raise
            except Exception:  # keep the worker alive no matter what
                log.exception("worker %s crashed; continuing", idx)
                await asyncio.sleep(1)

    def start(self) -> None:
        for i in range(self.s.settings.workers):
            self._tasks.append(asyncio.create_task(self._worker(i)))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
