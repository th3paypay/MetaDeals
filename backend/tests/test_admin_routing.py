"""Admin dashboard: who did the work (Spark vs Claude) and how long it took, plus regression-gate history."""

import json

from app.routers.admin import route_summary


def test_route_summary_counts_claude_and_latency():
    rs = [{"identification": {"route": ["local"]}, "timings_ms": {"total": 4000}},
          {"identification": {"route": ["local", "claude (unclear)"]}, "timings_ms": {"total": 9000}},
          {"identification": {"route": ["local", "claude failed"]}, "timings_ms": {"total": 5000}},
          {"kind": "item", "route": ["local", "barcode 123"], "timings_ms": {"total": 7000}}]
    s = route_summary(rs)
    assert s["single"] == {"scans": 3, "local_only_pct": 67, "claude_pct": 33, "p50_s": 5.0, "avg_s": 6.0}
    assert s["item"]["claude_pct"] == 0 and s["item"]["p50_s"] == 7.0


async def test_routing_endpoint(client, monkeypatch, tmp_path):
    from app.config import get_settings

    hist = tmp_path / "gate_history.jsonl"
    hist.write_text(json.dumps({"at": "2026-12-02 10:00:00", "pass": True, "problems": [], "metrics": {"tests_passed": 148}}) + "\n")
    monkeypatch.setattr(get_settings(), "gate_history_file", str(hist))
    r = await client.post("/admin/api/login", json={"username": "admin", "password": "test-admin-password"})
    assert r.status_code == 200
    d = (await client.get("/admin/api/routing?days=7")).json()
    assert d["gate_history"][0]["metrics"]["tests_passed"] == 148 and "scans" in d and "everyday" in d
