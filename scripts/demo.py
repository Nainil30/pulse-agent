"""Terminal walkthrough of every capability in ~10 seconds, no server, no API key.

    python scripts/demo.py

Uses a throwaway data folder so it never touches your real ./data.
"""
from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pulse.config import Settings  # noqa: E402
from pulse.dreaming import dream  # noqa: E402
from pulse.runtime import RunRejected, Runtime  # noqa: E402
from pulse.scheduler import Scheduler  # noqa: E402
from pulse.services import init_services  # noqa: E402


def say(title: str) -> None:
    print(f"\n\033[1;36m=== {title} ===\033[0m")


def ask(rt: Runtime, thread: str, text: str, **kw) -> dict:
    print(f"\033[1;33m> {text}\033[0m")
    run = rt.submit(thread, text, **kw)
    rt.drain()
    row = rt.s.db.one("SELECT * FROM runs WHERE id=?", (run["id"],))
    tools = [r["name"] for r in rt.s.db.q("SELECT name FROM audit WHERE run_id=? AND kind='tool_call'", (run["id"],))]
    print(f"  [run {row['status']}; tools: {' > '.join(tools) or '-'}]")
    answers = [m for m in rt.thread_messages(thread) if m["role"] == "assistant"]
    if row["status"] == "done" and answers:
        print("  " + answers[-1]["content"].replace("\n", "\n  "))
    return row


def main() -> None:
    tmp = tempfile.mkdtemp(prefix="pulse-demo-")
    rt = Runtime(init_services(Settings(data_dir=Path(tmp), enable_scheduler=False)))

    say("1. Proactive brief (tools + goal tracking)")
    ask(rt, "main", "give me my pulse brief")

    say("2. Human-in-the-loop: risky action pauses, waits, resumes")
    ask(rt, "main", "expedite DRAM-HBM3")
    pending = rt.pending_interrupts("main")
    print(f"  waiting for approval of: {pending[0]['name']}({pending[0]['args']['po_id']}, fee ${pending[0]['args']['expedite_fee_usd']:,.0f})")
    rt.decide("main", {pending[0]["id"]: {"type": "approve"}})
    rt.drain()
    print("  approved ->", [m for m in rt.thread_messages("main") if m["role"] == "assistant"][-1]["content"].splitlines()[-1])

    say("3. Governance: policy gateway blocks before a human is even asked")
    ask(rt, "main", "expedite BMC-AST with $9,000 fee")

    say("4. Long-term memory across threads")
    ask(rt, "t-a", "remember that I own the GPU program and prefer bullet points")
    ask(rt, "t-b", "hi")

    say("5. Event-driven: a supplier webhook wakes the agent, it schedules its own follow-up")
    notice = rt.s.world.inject_delay("PO-1001", 6)
    ask(rt, "inbox", f"Supplier notice: {notice['text']} Assess the impact on {notice['part_id']}.", kind="webhook")
    sch = rt.s.db.one("SELECT * FROM schedules WHERE created_by='agent'")
    print(f"  agent-created schedule: {sch['name']} @ {sch['next_run_at']}")
    rt.s.db.x("UPDATE schedules SET next_run_at=? WHERE id=?",
              ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), sch["id"]))
    fired = Scheduler(rt).tick()
    rt.drain()
    print(f"  ...time passes, scheduler fired {len(fired)} run(s) on the same thread -> "
          f"{rt.s.db.one('SELECT status FROM runs WHERE id=?', (fired[0]['run_id'],))['status']}")

    say("6. Dreaming: experience -> agent memory")
    print("  learned:", *dream(rt.s)["learned"], sep="\n   - ")

    say("7. Kill switch")
    rt.set_kill_switch(True)
    try:
        rt.submit("main", "give me my pulse brief")
    except RunRejected as e:
        print("  rejected:", e)
    rt.set_kill_switch(False)

    say("8. Durability")
    print("  every thread above lives in", Path(tmp) / "checkpoints.db",
          "- restart the process and `Runtime(...).thread_messages('main')` still returns it.")


if __name__ == "__main__":
    main()
