"""Scheduler: what makes the agent PROACTIVE instead of only reactive.

Schedules come from three places:
  - system : built-in (morning Pulse brief, nightly dreaming)
  - user   : created from the UI / API
  - agent  : created by the agent itself via the `schedule_followup` tool

Spec formats (UTC, dependency-free on purpose):
  every:30m | every:2h      recurring interval
  daily:08:00               once a day at HH:MM UTC
  at:2026-12-13T09:00:00+00:00   one-shot (deactivates after firing)
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from .db import new_id, now_iso
from .dreaming import dream
from .runtime import RunRejected, Runtime

log = logging.getLogger("pulse.scheduler")

PULSE_THREAD = "th_pulse_feed"

DEFAULT_SCHEDULES = [
    # id, name, spec, prompt, thread, job
    ("sch_morning_pulse", "Morning Pulse brief", "daily:08:00",
     "Heartbeat: run my morning Pulse brief - scan shortage risks and check goal progress.", PULSE_THREAD, "agent"),
    ("sch_dreaming", "Nightly dreaming (memory consolidation)", "daily:02:00", "", None, "dream"),
]


def next_run(spec: str, after: datetime) -> datetime | None:
    kind, _, val = spec.partition(":")
    if kind == "every":
        n, unit = int(val[:-1]), val[-1]
        return after + (timedelta(hours=n) if unit == "h" else timedelta(minutes=n))
    if kind == "daily":
        hh, mm = (int(x) for x in val.split(":"))
        cand = after.replace(hour=hh, minute=mm, second=0, microsecond=0)
        return cand if cand > after else cand + timedelta(days=1)
    if kind == "at":
        return datetime.fromisoformat(val)
    raise ValueError(f"Bad schedule spec: {spec}")


class Scheduler:
    def __init__(self, rt: Runtime):
        self.rt = rt
        self.db = rt.s.db
        self._task: asyncio.Task | None = None

    def ensure_defaults(self) -> None:
        now = datetime.now(timezone.utc)
        user = self.rt.s.settings.default_user
        self.rt.create_thread("Pulse feed (proactive briefs)", user, channel="schedule", thread_id=PULSE_THREAD)
        self.rt.create_thread("Supplier inbox (webhooks)", user, channel="webhook", thread_id="th_supplier_inbox")
        for sid, name, spec, prompt, thread, job in DEFAULT_SCHEDULES:
            if not self.db.one("SELECT id FROM schedules WHERE id=?", (sid,)):
                self.db.x("INSERT INTO schedules(id,name,spec,prompt,thread_id,job,created_by,user_id,active,next_run_at) "
                          "VALUES (?,?,?,?,?,?,?,?,1,?)",
                          (sid, name, spec, prompt, thread, job, "system", user, next_run(spec, now).isoformat(timespec="seconds")))

    def create(self, name: str, spec: str, prompt: str, thread_id: str | None, user_id: str, created_by: str = "user") -> dict:
        nr = next_run(spec, datetime.now(timezone.utc))
        sid = new_id("sch")
        self.db.x("INSERT INTO schedules(id,name,spec,prompt,thread_id,job,created_by,user_id,active,next_run_at) "
                  "VALUES (?,?,?,?,?,'agent',?,?,1,?)",
                  (sid, name, spec, prompt, thread_id, created_by, user_id, nr.isoformat(timespec="seconds")))
        return self.db.one("SELECT * FROM schedules WHERE id=?", (sid,))

    def fire(self, sch: dict) -> dict:
        """Run one schedule now (also used by the 'Run now' button)."""
        now = datetime.now(timezone.utc)
        result: dict = {"schedule": sch["id"]}
        if sch["job"] == "dream":
            result["dream"] = dream(self.rt.s)
        else:
            tid = sch["thread_id"] or self.rt.create_thread(sch["name"], sch["user_id"], channel="schedule")["id"]
            try:
                run = self.rt.submit(tid, f"[Scheduled: {sch['name']}] {sch['prompt']}", kind="scheduled", user_id=sch["user_id"])
                result["run_id"] = run["id"]
            except RunRejected as e:
                result["skipped"] = str(e)
        if sch["spec"].startswith("at:"):
            self.db.x("UPDATE schedules SET active=0, last_run_at=? WHERE id=?", (now_iso(), sch["id"]))
        else:
            nr = next_run(sch["spec"], now)
            self.db.x("UPDATE schedules SET last_run_at=?, next_run_at=? WHERE id=?",
                      (now_iso(), nr.isoformat(timespec="seconds"), sch["id"]))
        self.db.add_event(sch["thread_id"] or "system", result.get("run_id"), "schedule_fired", {"name": sch["name"], **result})
        return result

    def tick(self) -> list[dict]:
        if self.db.get_kv("kill_switch") == "on":
            return []
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        due = self.db.q("SELECT * FROM schedules WHERE active=1 AND next_run_at <= ? ORDER BY next_run_at", (now,))
        return [self.fire(s) for s in due]

    async def _loop(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.tick)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("scheduler tick failed")
            await asyncio.sleep(self.rt.s.settings.scheduler_tick_seconds)

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
