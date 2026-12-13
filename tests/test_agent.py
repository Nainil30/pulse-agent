"""End-to-end tests of every persistent-agent capability, fully offline."""
from datetime import datetime, timedelta, timezone

import pytest

from pulse.dreaming import dream
from pulse.memory import AGENT_NS, list_texts, render_for_prompt
from pulse.runtime import RunRejected, Runtime
from pulse.scheduler import Scheduler, next_run
from tests.conftest import ask, first_interrupt_id, last_answer, tools_used


# ---------------------------------------------------------------- world model
def test_world_flags_line_down_parts(rt):
    risks = {r.part_id: r.level for r in rt.s.world.scan(30)}
    assert risks["DRAM-HBM3"] == "line_down"
    assert risks["BMC-AST"] == "line_down"
    assert risks["NIC-800G"] == "ok"


def test_expedite_fixes_risk(rt):
    w = rt.s.world
    w.expedite("DRAM-HBM3", days=6)
    assert w.risk(w.part("DRAM-HBM3")).level != "line_down"


# ---------------------------------------------------------------- core run
def test_pulse_brief_uses_tools_and_records_goal(rt):
    run = ask(rt, "t1", "give me my pulse brief")
    assert run["status"] == "done"
    assert tools_used(rt, run["id"]) == ["scan_shortage_risks", "check_goal_progress"]
    assert "LINE-DOWN" in last_answer(rt, "t1")
    assert rt.s.db.one("SELECT COUNT(*) n FROM goal_metrics")["n"] == 1


# ---------------------------------------------------------------- human in the loop
def test_supplier_email_requires_approval_then_sends(rt):
    run = ask(rt, "t2", "expedite DRAM-HBM3")
    assert run["status"] == "awaiting_approval"
    assert rt.s.db.one("SELECT COUNT(*) n FROM outbox")["n"] == 0      # nothing sent yet
    assert rt.approvals()[0]["interrupts"][0]["name"] == "send_supplier_email"

    rt.decide("t2", {first_interrupt_id(rt, "t2"): {"type": "approve"}})
    rt.drain()
    assert rt.s.db.one("SELECT COUNT(*) n FROM outbox")["n"] == 1
    assert "Supplier accepted" in last_answer(rt, "t2")
    assert rt.approvals() == []


def test_rejected_email_is_not_sent(rt):
    ask(rt, "t3", "expedite DRAM-HBM3")
    rt.decide("t3", {first_interrupt_id(rt, "t3"): {"type": "reject", "message": "too pricey"}})
    rt.drain()
    assert rt.s.db.one("SELECT COUNT(*) n FROM outbox")["n"] == 0
    assert "did **not** send" in last_answer(rt, "t3")


def test_new_message_blocked_while_waiting_for_approval(rt):
    ask(rt, "t4", "expedite DRAM-HBM3")
    with pytest.raises(RunRejected):
        rt.submit("t4", "hello")


# ---------------------------------------------------------------- governance
def test_policy_gateway_blocks_fee_over_cap_before_asking_a_human(rt):
    run = ask(rt, "t5", "expedite BMC-AST with $9,000 fee")
    assert run["status"] == "done"                     # no approval was even requested
    assert rt.pending_interrupts("t5") == []
    assert rt.s.db.one("SELECT COUNT(*) n FROM outbox")["n"] == 0
    assert rt.s.db.one("SELECT COUNT(*) n FROM audit WHERE kind='policy'")["n"] == 1
    assert "policy gateway blocked" in last_answer(rt, "t5")


def test_kill_switch_stops_new_work(rt):
    rt.set_kill_switch(True)
    with pytest.raises(RunRejected):
        rt.submit("t6", "give me my pulse brief")
    rt.set_kill_switch(False)
    assert ask(rt, "t6", "give me my pulse brief")["status"] == "done"


# ---------------------------------------------------------------- long-term memory
def test_user_memory_survives_across_threads(rt):
    ask(rt, "a", "remember that I own the GPU program")
    ask(rt, "b", "hi")                                     # brand-new thread
    answer = last_answer(rt, "b")
    assert "Welcome back" in answer and "GPU program" in answer


def test_short_term_memory_is_durable_per_thread(rt):
    ask(rt, "c", "check HBM")
    rt2 = Runtime(rt.s)                                    # new runtime object = "restart"
    roles = [m["role"] for m in rt2.thread_messages("c")]
    assert roles[0] == "user" and "assistant" in roles


# ---------------------------------------------------------------- durable execution
def test_crashed_run_resumes_from_checkpoint(rt):
    run = rt.submit("d", "give me my pulse brief")
    claimed = rt.claim_next()                              # worker picks it up ...
    cfg = {"configurable": {"thread_id": "d"}}
    from langchain_core.messages import HumanMessage
    from pulse.services import AgentContext
    stream = rt.agent.stream({"messages": [HumanMessage("give me my pulse brief")]}, cfg,
                             context=AgentContext("nainil", "d", claimed["id"]), stream_mode="updates")
    next(stream)                                           # ... runs ONE step ...
    stream.close()                                         # ... and the process "dies"

    restarted = Runtime(rt.s)
    assert restarted.recover() == [run["id"]]
    restarted.drain()
    row = rt.s.db.one("SELECT * FROM runs WHERE id=?", (run["id"],))
    assert row["status"] == "done" and row["attempts"] == 2
    msgs = restarted.thread_messages("d")
    assert [m["role"] for m in msgs].count("user") == 1     # input not duplicated
    assert "LINE-DOWN" in last_answer(restarted, "d")


# ---------------------------------------------------------------- double texting
def test_double_texting_enqueue_and_reject(rt):
    r1 = rt.submit("e", "check HBM")
    r2 = rt.submit("e", "check PMIC")                      # default: enqueue
    assert rt.claim_next()["id"] == r1["id"]
    assert rt.claim_next() is None                         # same thread busy -> r2 waits
    with pytest.raises(RunRejected):
        rt.submit("e", "check GPU", multitask="reject")
    rt.execute(rt.s.db.one("SELECT * FROM runs WHERE id=?", (r1["id"],)))
    rt.drain()
    assert rt.s.db.one("SELECT status FROM runs WHERE id=?", (r2["id"],))["status"] == "done"


def test_priority_interactive_before_scheduled(rt):
    rt.submit("s1", "give me my pulse brief", kind="scheduled")
    hot = rt.submit("s2", "check HBM", kind="interactive")
    assert rt.claim_next()["id"] == hot["id"]


# ---------------------------------------------------------------- proactivity
def test_agent_schedules_its_own_followup_and_it_fires(rt):
    run = ask(rt, "f", "remind me in 1 minute to recheck PMIC-48V")
    assert "schedule_followup" in tools_used(rt, run["id"])
    sch = rt.s.db.one("SELECT * FROM schedules WHERE created_by='agent'")
    assert sch and sch["thread_id"] == "f"

    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="seconds")
    rt.s.db.x("UPDATE schedules SET next_run_at=? WHERE id=?", (past, sch["id"]))
    fired = Scheduler(rt).tick()
    assert fired and fired[0]["run_id"]
    rt.drain()
    assert rt.s.db.one("SELECT active FROM schedules WHERE id=?", (sch["id"],))["active"] == 0
    assert rt.s.db.one("SELECT kind, status FROM runs WHERE id=?", (fired[0]["run_id"],)) == {"kind": "scheduled", "status": "done"}


def test_schedule_specs():
    t = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)
    assert next_run("every:30m", t) == t + timedelta(minutes=30)
    assert next_run("daily:08:00", t).day == 14
    assert next_run("daily:10:00", t).hour == 10


def test_supplier_notice_triggers_followup(rt):
    notice = rt.s.world.inject_delay("PO-1002", 5)
    run = ask(rt, "inbox", f"Supplier notice: {notice['text']} Assess the impact on {notice['part_id']}.", kind="webhook")
    assert tools_used(rt, run["id"]) == ["check_part", "schedule_followup"]


# ---------------------------------------------------------------- dreaming
def test_dreaming_turns_experience_into_agent_memory(rt):
    ask(rt, "g", "expedite DRAM-HBM3")
    rt.decide("g", {first_interrupt_id(rt, "g"): {"type": "reject", "message": "too pricey"}})
    rt.drain()
    rt.s.db.audit(None, None, "system", "supplier_delay", {"supplier": "Nova Memory"})
    out = dream(rt.s)
    learned = list_texts(rt.s.store, AGENT_NS)
    assert any("rejected" in l for l in learned)
    assert any("Nova Memory slipped" in l for l in learned)
    assert "WHAT YOU HAVE LEARNED" in render_for_prompt(rt.s.store, "nainil")
    assert dream(rt.s)["learned"] == []                  # incremental: nothing new the 2nd time
    assert out["learned"]
