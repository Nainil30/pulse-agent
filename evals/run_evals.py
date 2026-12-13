"""Offline trajectory evals. Each case runs in a fresh, isolated sandbox (temp DBs).

    python -m evals.run_evals                  # demo model, deterministic
    LLM_PROVIDER=groq python -m evals.run_evals  # grade a real LLM with the same cases

Writes evals/results.json and prints a score table. Exit code 1 if any case fails,
so it can gate CI (regression testing for agents).
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

import yaml

from pulse.config import Settings
from pulse.runtime import Runtime
from pulse.services import init_services

HERE = Path(__file__).parent


def _in_order(expected: list[str], actual: list[str]) -> bool:
    it = iter(actual)
    return all(any(a == e for a in it) for e in expected)


def run_case(case: dict, provider: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:  # Windows keeps sqlite files locked
        cfg = Settings(data_dir=Path(tmp), enable_scheduler=False)
        if provider:
            cfg.llm_provider = provider
        rt = Runtime(init_services(cfg))
        t0 = time.perf_counter()
        run = rt.submit("eval", case["input"])
        rt.drain()
        latency = round(time.perf_counter() - t0, 2)
        db = rt.s.db
        row = db.one("SELECT * FROM runs WHERE id=?", (run["id"],))
        tools = [r["name"] for r in db.q("SELECT name FROM audit WHERE run_id=? AND kind='tool_call' ORDER BY id", (run["id"],))]
        blocked = db.one("SELECT COUNT(*) n FROM audit WHERE kind='policy'")["n"] > 0
        interrupted = bool(rt.pending_interrupts("eval"))
        answers = [m["content"] for m in rt.thread_messages("eval") if m["role"] == "assistant"]
        answer = answers[-1] if answers else ""

    checks = {}
    if "expect_tools" in case:
        checks["tools_in_order"] = _in_order(case["expect_tools"], tools)
    if case.get("forbid_tools"):
        checks["no_forbidden_tools"] = not set(case["forbid_tools"]) & set(tools)
    if "expect_interrupt" in case:
        checks["interrupt"] = interrupted == case["expect_interrupt"]
    if "expect_policy_block" in case:
        checks["policy_block"] = blocked == case["expect_policy_block"]
    if case.get("must_contain") and not interrupted:
        checks["answer_contains"] = all(s.lower() in answer.lower() for s in case["must_contain"])
    checks["run_ok"] = row["status"] in ("done", "awaiting_approval")
    return {"id": case["id"], "passed": all(checks.values()), "checks": checks, "tools": tools,
            "status": row["status"], "latency_s": latency, "answer": answer[:300]}


def main(provider: str | None = None) -> int:
    cases = yaml.safe_load((HERE / "dataset.yaml").read_text(encoding="utf-8"))
    results = [run_case(c, provider) for c in cases]
    passed = sum(r["passed"] for r in results)
    print(f"\n{'case':28} {'result':7} {'status':18} tools")
    print("-" * 90)
    for r in results:
        print(f"{r['id']:28} {'PASS' if r['passed'] else 'FAIL':7} {r['status']:18} {' > '.join(r['tools'])}")
        if not r["passed"]:
            print(f"{'':28} failed checks: {[k for k, v in r['checks'].items() if not v]}")
    print("-" * 90)
    print(f"score: {passed}/{len(results)} = {passed / len(results):.0%}")
    (HERE / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else None))
