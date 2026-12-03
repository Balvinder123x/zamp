"""API + workflow tests through FastAPI's TestClient (isolated runtime directory)."""
import io
import time

import pytest
from fastapi.testclient import TestClient

from app.main import app

from .conftest import SAMPLE


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        c.put("/api/policy", json={"demo_pacing_ms": 0, "ai_engine": "local"})
        c.post("/api/admin/reset-demo")
        yield c


def wait(client, run_id, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = client.get(f"/api/runs/{run_id}").json()
        if r["status"] in ("completed", "failed"):
            return r
        time.sleep(0.2)
    raise AssertionError("run did not finish")


def test_health(client):
    h = client.get("/api/health").json()
    assert h["status"] == "ok" and len(h["stages"]) == 9


def test_upload_rejects_bad_files(client):
    r = client.post("/api/runs", files={"files": ("notes.txt", b"hello", "text/plain")})
    assert r.status_code == 400 and "Unsupported" in r.json()["error"]
    r = client.post("/api/runs", files={"files": ("fake.pdf", b"not a pdf at all", "application/pdf")})
    assert r.status_code == 400 and "valid PDF" in r.json()["error"]
    r = client.post("/api/runs", files={"files": ("empty.pdf", b"", "application/pdf")})
    assert r.status_code == 400


def test_corrupted_pdf_fails_gracefully(client):
    r = client.post("/api/runs", files={"files": ("broken.pdf", b"%PDF-1.4\n garbage \x00\x01", "application/pdf")})
    run = wait(client, r.json()["run_ids"][0])
    assert run["status"] == "failed" and run["route_to"] == "AP Team"   # never silently dropped


def test_non_invoice_pdf_is_recognised(client):
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(72, 750, "Dear Sir, please find our new product catalogue enclosed. Warm regards.")
    c.drawString(72, 730, "We look forward to doing business with you this festive season and beyond.")
    c.save()
    r = client.post("/api/runs", files={"files": ("letter.pdf", buf.getvalue(), "application/pdf")})
    run = wait(client, r.json()["run_ids"][0])
    assert run["final_status"] == "REJECTED" and "not recognised as an invoice" in run["headline"]


def test_upload_events_and_dashboard(client):
    r = client.post("/api/runs", files={"files": ("inv.pdf", SAMPLE["happy"].read_bytes(), "application/pdf")})
    run = wait(client, r.json()["run_ids"][0])
    assert run["final_status"] == "APPROVED"
    kinds = [e["kind"] for e in _events(client, run["run_id"])]
    assert kinds.count("stage_start") == 9 and kinds[-1] == "run_end"
    dash = client.get("/api/dashboard").json()
    assert dash["totals"]["approved"] >= 1
    assert client.get(f"/api/runs/{run['run_id']}/preview/0").headers["content-type"] == "image/jpeg"


def _events(client, run_id):
    import json
    with client.stream("GET", f"/api/runs/{run_id}/events") as s:
        return [json.loads(line[6:]) for line in s.iter_lines() if line.startswith("data: ") and line != "data: {}"]


def test_fraud_review_requires_callback_confirmation(client):
    rid = client.post("/api/samples/bank-fraud/run").json()["run_id"]
    run = wait(client, rid)
    assert run["final_status"] == "ON_HOLD"
    r = client.post(f"/api/runs/{rid}/review", json={"action": "approve", "comment": ""})
    assert r.status_code == 400                                     # reason mandatory
    r = client.post(f"/api/runs/{rid}/review", json={"action": "approve", "comment": "looks fine to me"})
    assert r.status_code == 400                                     # must confirm call-back
    r = client.post(f"/api/runs/{rid}/review", json={"action": "approve", "reviewer": "Priya (AP Lead)",
                                                      "comment": "Verified by call to number on file; master updated"})
    assert r.status_code == 200 and r.json()["final_status"] == "APPROVED"
    ledger = client.get("/api/master/ledger").json()
    assert any(l["invoice_number"] == "APX/2026-27/1186" for l in ledger)
    audit = client.get(f"/api/runs/{rid}").json()["audit"]
    assert any(a["action"] == "review_approve" for a in audit)
    # an approved invoice cannot be reviewed again or re-run
    assert client.post(f"/api/runs/{rid}/review", json={"action": "reject", "comment": "changed mind"}).status_code == 409
    assert client.post(f"/api/runs/{rid}/rerun").status_code == 409


def test_policy_change_then_rerun(client):
    rid = client.post("/api/samples/variance/run").json()["run_id"]
    assert wait(client, rid)["final_status"] == "APPROVED"
    client.post("/api/admin/reset-demo")
    client.put("/api/policy", json={"price_tolerance_pct": 1.0, "demo_pacing_ms": 0, "ai_engine": "local"})
    rid = client.post("/api/samples/variance/run").json()["run_id"]
    assert wait(client, rid)["final_status"] == "ON_HOLD"
    client.put("/api/policy", json={"price_tolerance_pct": 2.0})
    new = client.post(f"/api/runs/{rid}/rerun").json()["run_id"]
    assert wait(client, new)["final_status"] == "APPROVED"          # superseded run doesn't count as a duplicate
    assert client.get(f"/api/runs/{rid}").json()["final_status"] == "SUPERSEDED"


def test_outbox_send_writes_eml(client):
    rid = client.post("/api/samples/missing/run").json()["run_id"]
    run = wait(client, rid)
    oid = run["outbox"][0]["id"]
    r = client.post(f"/api/outbox/{oid}/send").json()
    assert r["status"] == "SENT" and r["file"].endswith(".eml")


def test_scenario_lab_isolated_and_green(client):
    before = len(client.get("/api/master/ledger").json())
    client.post("/api/policy/reset")
    client.put("/api/policy", json={"demo_pacing_ms": 0, "ai_engine": "local"})
    r = client.post("/api/lab/run").json()
    assert r["passed"] == r["total"], [x for x in r["results"] if not x["pass"]]
    assert len(client.get("/api/master/ledger").json()) == before   # lab never touches live data
