"""Smoke test of the HTTP layer, with real background workers running."""
import time

from fastapi.testclient import TestClient


def test_api_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("PULSE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "demo")
    monkeypatch.setenv("ENABLE_SCHEDULER", "false")
    import pulse.config as config
    monkeypatch.setattr(config, "settings", config.Settings())
    import pulse.services as services
    monkeypatch.setattr(services, "default_settings", config.settings)
    from pulse.server import app

    with TestClient(app) as c:
        assert c.get("/api/health").json()["ok"]
        tid = c.post("/api/threads", json={"title": "api"}).json()["id"]
        c.post(f"/api/threads/{tid}/runs", json={"message": "expedite DRAM-HBM3"})
        for _ in range(80):
            if c.get("/api/approvals").json():
                break
            time.sleep(0.1)
        appr = c.get("/api/approvals").json()
        assert appr and appr[0]["thread_id"] == tid
        iid = appr[0]["interrupts"][0]["id"]
        c.post(f"/api/approvals/{tid}", json={"decisions": {iid: {"type": "approve"}}})
        for _ in range(80):
            if c.get("/api/outbox").json():
                break
            time.sleep(0.1)
        assert len(c.get("/api/outbox").json()) == 1
        run_id = c.get("/api/runs").json()[-1]["id"]
        assert any(r["kind"] == "model_call" for r in c.get(f"/api/runs/{run_id}/trace").json())
        assert c.get(f"/api/events?thread_id={tid}").json()
        assert "agent" in c.get("/api/memory").json()
        assert c.post("/api/webhooks/supplier", json={"po": "PO-1001", "delay_days": 4}).json()["run_id"]
        assert c.post("/api/world/advance").json()["sim_day"] == 1
        assert c.post("/api/kill?on=true").json()["kill_switch"] == "on"
        assert c.post(f"/api/threads/{tid}/runs", json={"message": "hi"}).status_code == 409
