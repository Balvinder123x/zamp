"""Ledgerly API + static UI.

    uvicorn app.main:app --port 8000
"""
from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import os
import re
import shutil
import tempfile
import threading
import time
from collections import Counter, defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .config import BUYER, CLAUDE_MODEL, POLICY_SPEC, RUNTIME_DIR, SAMPLES_DIR, STATIC_DIR, ensure_dirs
from .db import Store, now_iso
from .pipeline.document import IMAGE_EXT, ocr_status
from .pipeline.extract_claude import claude_configured
from .pipeline.runner import STAGES, Worker, process

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("ledgerly")

ALLOWED = (".pdf",) + IMAGE_EXT
MAX_BYTES = 15 * 1024 * 1024


class State:
    store: Store
    worker: Worker


S = State()


def _load_dotenv():
    env = Path(__file__).resolve().parent.parent / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _inbox_watcher(store: Store, worker: Worker):
    """Simulates the AP mailbox: any PDF/image dropped into runtime/inbox is picked up automatically."""
    inbox = store.dir / "inbox"
    while True:
        try:
            for p in sorted(inbox.iterdir()):
                if p.suffix.lower() not in ALLOWED or not p.is_file():
                    continue
                # wait until the file is fully written
                size = p.stat().st_size
                time.sleep(0.5)
                if p.stat().st_size != size:
                    continue
                _enqueue_file(p.read_bytes(), p.name, "email-inbox")
                p.unlink()
        except Exception:  # pragma: no cover
            log.exception("inbox watcher error")
        time.sleep(2)


@asynccontextmanager
async def lifespan(app: FastAPI):
    _load_dotenv()
    ensure_dirs()
    S.store = Store(RUNTIME_DIR / "ledgerly.db")
    S.worker = Worker(S.store)
    # runs interrupted by a restart are re-queued
    for r in S.store.q("SELECT run_id, file_path, filename FROM runs WHERE status IN ('queued','running')"):
        S.store.execute("DELETE FROM run_events WHERE run_id = ?", (r["run_id"],))
        S.store.update("runs", "run_id", r["run_id"], {"status": "queued"})
        S.worker.submit(r["run_id"], r["file_path"], r["filename"])
    threading.Thread(target=_inbox_watcher, args=(S.store, S.worker), daemon=True, name="inbox").start()
    log.info("Ledgerly %s ready — extraction: %s, OCR: %s", __version__,
             "Claude " + CLAUDE_MODEL if claude_configured() else "local", ocr_status())
    yield


app = FastAPI(title="Ledgerly — AP invoice automation", version=__version__, lifespan=lifespan)


# ----------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------
def _safe_name(name: str) -> str:
    name = os.path.basename(name or "invoice.pdf")
    return re.sub(r"[^A-Za-z0-9._\-() ]", "_", name)[:120] or "invoice.pdf"


def _enqueue_file(data: bytes, filename: str, source: str, sample_id: str | None = None) -> str:
    filename = _safe_name(filename)
    if not filename.lower().endswith(ALLOWED):
        raise HTTPException(415, f"Unsupported file type: {filename}. Upload a PDF or an image.")
    if len(data) == 0:
        raise HTTPException(400, f"{filename} is empty.")
    if len(data) > MAX_BYTES:
        raise HTTPException(413, f"{filename} is larger than 15 MB.")
    if filename.lower().endswith(".pdf") and not data.startswith(b"%PDF"):
        raise HTTPException(400, f"{filename} is not a valid PDF (bad header).")
    run_id = S.store.create_run(source=source, filename=filename, file_path="", mime=mimetypes.guess_type(filename)[0],
                                sample_id=sample_id)
    path = S.store.dir / "uploads" / f"{run_id}__{filename}"
    path.write_bytes(data)
    S.store.update("runs", "run_id", run_id, {"file_path": str(path)})
    S.store.audit(run_id, source, "received", filename)
    S.worker.submit(run_id, str(path), filename)
    return run_id


def _manifest() -> list[dict]:
    return json.loads((SAMPLES_DIR / "manifest.json").read_text(encoding="utf-8"))


# ----------------------------------------------------------------------------
# System
# ----------------------------------------------------------------------------
@app.get("/api/health")
def health():
    policy = S.store.get_policy()
    use_claude = policy["ai_engine"] != "local" and claude_configured()
    return {"status": "ok", "version": __version__, "buyer": BUYER,
            "extraction_engine": f"Claude ({CLAUDE_MODEL})" if use_claude else "Local engine",
            "claude_configured": claude_configured(), "ocr": ocr_status(), "queue": S.worker.pending(),
            "stages": [{"id": s, "label": l} for s, l in STAGES]}


# ----------------------------------------------------------------------------
# Runs
# ----------------------------------------------------------------------------
@app.post("/api/runs")
async def upload(files: list[UploadFile] = File(...)):
    ids, errors = [], []
    for f in files:
        data = await f.read()
        try:
            ids.append(_enqueue_file(data, f.filename, "upload"))
        except HTTPException as e:
            errors.append({"file": f.filename, "error": e.detail})
    if not ids and errors:
        raise HTTPException(400, errors[0]["error"])
    return {"run_ids": ids, "errors": errors}


@app.get("/api/samples")
def samples():
    out = []
    for m in _manifest():
        p = SAMPLES_DIR / m["file"]
        out.append({**m, "available": p.exists(), "kb": round(p.stat().st_size / 1024, 1) if p.exists() else None})
    return out


@app.get("/api/samples/{sample_id}/file")
def sample_file(sample_id: str):
    m = next((m for m in _manifest() if m["id"] == sample_id), None)
    if not m:
        raise HTTPException(404, "Unknown sample")
    return FileResponse(SAMPLES_DIR / m["file"], media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{m["file"]}"'})


@app.post("/api/samples/{sample_id}/run")
def run_sample(sample_id: str):
    m = next((m for m in _manifest() if m["id"] == sample_id), None)
    if not m:
        raise HTTPException(404, "Unknown sample")
    return {"run_id": _enqueue_file((SAMPLES_DIR / m["file"]).read_bytes(), m["file"], "sample", sample_id)}


@app.post("/api/samples/run-all")
def run_all_samples():
    return {"run_ids": [_enqueue_file((SAMPLES_DIR / m["file"]).read_bytes(), m["file"], "sample", m["id"])
                        for m in _manifest()]}


@app.get("/api/runs")
def list_runs(status: str | None = None, q: str | None = None, limit: int = 300):
    rows = S.store.runs(limit)
    if status:
        rows = [r for r in rows if (r["final_status"] or r["status"]).upper() == status.upper()
                or r["status"] == status.lower()]
    if q:
        ql = q.lower()
        rows = [r for r in rows if any(ql in str(r.get(k) or "").lower()
                                       for k in ("run_id", "vendor_name", "invoice_number", "po_number", "filename", "headline"))]
    return rows


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    r = S.store.run(run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    r["audit"] = S.store.q("SELECT * FROM audit_log WHERE run_id = ? ORDER BY id", (run_id,))
    r["outbox"] = S.store.q("SELECT * FROM outbox WHERE run_id = ? ORDER BY id", (run_id,))
    return r


@app.get("/api/runs/{run_id}/file")
def run_file(run_id: str):
    r = S.store.run(run_id)
    if not r or not r.get("file_path") or not Path(r["file_path"]).exists():
        raise HTTPException(404, "File not found")
    return FileResponse(r["file_path"], media_type=r.get("mime") or "application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{r["filename"]}"'})


@app.get("/api/runs/{run_id}/preview/{page}")
def run_preview(run_id: str, page: int = 0):
    """PNG render of a page — reliable in every browser (no PDF plug-in needed)."""
    r = S.store.run(run_id)
    if not r or not r.get("file_path") or not Path(r["file_path"]).exists():
        raise HTTPException(404, "File not found")
    src = Path(r["file_path"])
    if src.suffix.lower() in IMAGE_EXT:
        return FileResponse(src)
    cache = S.store.dir / "uploads" / f"{run_id}__p{page}.jpg"
    if not cache.exists():
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(src.read_bytes())
        try:
            if page < 0 or page >= len(pdf):
                raise HTTPException(404, "No such page")
            pdf[page].render(scale=1.7).to_pil().convert("RGB").save(cache, "JPEG", quality=85)
        finally:
            pdf.close()
    return FileResponse(cache, media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})


@app.get("/api/runs/{run_id}/events")
async def run_events(run_id: str, request: Request, after: int = 0):
    if not S.store.run(run_id):
        raise HTTPException(404, "Run not found")

    async def gen():
        last = after
        idle = 0
        while True:
            if await request.is_disconnected():
                break
            events = await asyncio.to_thread(S.store.events, run_id, last)
            for e in events:
                last = e["id"]
                yield f"id: {e['id']}\nevent: message\ndata: {json.dumps(e, default=str)}\n\n"
                if e["kind"] == "run_end":
                    yield "event: end\ndata: {}\n\n"
                    return
            idle = 0 if events else idle + 1
            if idle and idle % 40 == 0:
                yield ": keep-alive\n\n"
            await asyncio.sleep(0.15)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class Review(BaseModel):
    action: str            # approve | reject
    comment: str
    reviewer: str = "AP Reviewer"


@app.post("/api/runs/{run_id}/review")
def review(run_id: str, body: Review):
    r = S.store.run(run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    if r["final_status"] != "ON_HOLD":
        raise HTTPException(409, f"Only invoices on hold can be reviewed (this one is {r['final_status']}).")
    if body.action not in ("approve", "reject"):
        raise HTTPException(400, "action must be 'approve' or 'reject'")
    if len(body.comment.strip()) < 5:
        raise HTTPException(400, "A reason is required for every human decision (audit trail).")
    res = r.get("result") or {}
    if body.action == "approve":
        checks = res.get("checks", [])
        fraud = [c for c in checks if c["id"] == "BANK_MATCH" and c["status"] == "fail"]
        if fraud and "verified" not in body.comment.lower() and "call" not in body.comment.lower():
            raise HTTPException(400, "Bank-detail change: approval requires a comment confirming call-back verification "
                                     "(e.g. 'Verified by call to number on file').")
        inv = res.get("invoice") or {}
        if r.get("vendor_id"):
            ledger_id = S.store.post_to_ledger(run_id, inv, r["vendor_id"], r.get("po_number"),
                                               (res.get("po_match") or {}).get("allocations") or [], r.get("file_hash"))
            S.store.audit(run_id, body.reviewer, "posted", f"Posted to ledger as {ledger_id} after review")
        status = "APPROVED"
    else:
        status = "REJECTED"
    S.store.update("runs", "run_id", run_id, {"final_status": status, "reviewer": body.reviewer,
                                              "review_comment": body.comment.strip(), "reviewed_at": now_iso()})
    S.store.audit(run_id, body.reviewer, f"review_{body.action}", body.comment.strip())
    return S.store.run(run_id)


@app.post("/api/runs/{run_id}/rerun")
def rerun(run_id: str):
    r = S.store.run(run_id)
    if not r or not Path(r.get("file_path") or "").exists():
        raise HTTPException(404, "Run or file not found")
    if r["final_status"] == "APPROVED":
        raise HTTPException(409, "Approved invoices are already posted; re-running would double-post.")
    S.store.update("runs", "run_id", run_id, {"final_status": "SUPERSEDED"})
    S.store.audit(run_id, "AP Reviewer", "superseded", "Re-run requested (e.g. after a policy change)")
    data = Path(r["file_path"]).read_bytes()
    return {"run_id": _enqueue_file(data, r["filename"], "re-run", r.get("sample_id"))}


# ----------------------------------------------------------------------------
# Dashboard
# ----------------------------------------------------------------------------
@app.get("/api/dashboard")
def dashboard():
    runs = [r for r in S.store.runs(5000) if r["status"] in ("completed", "failed")]
    counted = [r for r in runs if r["final_status"] != "SUPERSEDED"]
    by_status = Counter(r["final_status"] for r in counted)
    auto = [r for r in counted if r["decision"] == "APPROVED"]
    total_value = sum(r["total"] or 0 for r in counted)
    protected = sum(r["value_protected"] or 0 for r in counted if r["final_status"] != "APPROVED")
    durations = [r["duration_ms"] for r in counted if r.get("duration_ms")]
    # exceptions by reason
    reasons = Counter()
    routes = Counter()
    for r in counted:
        if r["decision"] in ("ON_HOLD", "REJECTED"):
            routes[r["route_to"] or "AP Team"] += 1
            reasons[(r["headline"] or "").split(" — ", 1)[-1].split(" (+")[0]] += 1
    # last 14 days series
    today = datetime.now().date()
    days = [(today - timedelta(days=i)).isoformat() for i in range(13, -1, -1)]
    series = {d: {"APPROVED": 0, "ON_HOLD": 0, "REJECTED": 0} for d in days}
    for r in counted:
        d = (r["created_at"] or "")[:10]
        if d in series and r["final_status"] in series[d]:
            series[d][r["final_status"]] += 1
    return {
        "totals": {"processed": len(counted), "approved": by_status.get("APPROVED", 0),
                   "on_hold": by_status.get("ON_HOLD", 0), "rejected": by_status.get("REJECTED", 0),
                   "auto_approved": len(auto), "touchless_rate": round(len(auto) / len(counted), 3) if counted else None,
                   "value_processed": round(total_value, 2), "value_protected": round(protected, 2),
                   "avg_seconds": round(sum(durations) / len(durations) / 1000, 1) if durations else None,
                   "in_queue": S.worker.pending() + len([r for r in S.store.runs(500) if r["status"] in ("queued", "running")])},
        "series": [{"date": d, **v} for d, v in series.items()],
        "reasons": [{"reason": k, "count": v} for k, v in reasons.most_common(8)],
        "routes": [{"route": k, "count": v} for k, v in routes.most_common()],
        "review_queue": [r for r in counted if r["final_status"] == "ON_HOLD"][:20],
    }


# ----------------------------------------------------------------------------
# Master data, policy, outbox, audit
# ----------------------------------------------------------------------------
@app.get("/api/master/vendors")
def vendors():
    return S.store.vendors()


@app.get("/api/master/pos")
def pos():
    return S.store.all_pos()


@app.get("/api/master/ledger")
def ledger():
    return S.store.ledger()


@app.get("/api/master/grns")
def grns():
    return S.store.goods_receipts()


@app.get("/api/policy")
def get_policy():
    values = S.store.get_policy()
    return [{"key": k, "value": values[k], "default": spec[0], "type": spec[1].__name__, "label": spec[2], "help": spec[3]}
            for k, spec in POLICY_SPEC.items()]


@app.put("/api/policy")
def put_policy(values: dict):
    try:
        S.store.set_policy(values)
    except (TypeError, ValueError) as e:
        raise HTTPException(400, f"Invalid value: {e}")
    S.store.audit(None, "AP Lead", "policy_changed", json.dumps(values))
    return get_policy()


@app.post("/api/policy/reset")
def reset_policy():
    S.store.reset_policy()
    S.store.audit(None, "AP Lead", "policy_reset", "Defaults restored")
    return get_policy()


@app.get("/api/outbox")
def outbox():
    return S.store.q("SELECT * FROM outbox ORDER BY id DESC LIMIT 200")


@app.post("/api/outbox/{oid}/send")
def send_email(oid: int):
    m = S.store.one("SELECT * FROM outbox WHERE id = ?", (oid,))
    if not m:
        raise HTTPException(404, "Message not found")
    eml = S.store.dir / "outbox" / f"{oid:05d}.eml"
    eml.write_text(f"From: ap@brightline.example.in\nTo: {m['to_addr']}\nSubject: {m['subject']}\n"
                   f"Date: {datetime.now():%a, %d %b %Y %H:%M:%S}\n\n{m['body']}\n", encoding="utf-8")
    S.store.update("outbox", "id", oid, {"status": "SENT"})
    S.store.audit(m["run_id"], "AP Reviewer", "email_sent", f"{m['subject']} → {m['to_addr']}")
    return {"status": "SENT", "file": eml.name}


@app.get("/api/audit")
def audit():
    return S.store.q("SELECT * FROM audit_log ORDER BY id DESC LIMIT 300")


@app.post("/api/admin/reset-demo")
def reset_demo():
    if S.worker.pending():
        raise HTTPException(409, "Wait for queued invoices to finish before resetting.")
    S.store.reset_demo()
    for sub in ("uploads", "exports", "outbox"):
        for p in (S.store.dir / sub).glob("*"):
            p.unlink(missing_ok=True)
    return {"status": "reset"}


# ----------------------------------------------------------------------------
# Scenario Lab — regression run of every sample in an isolated sandbox
# ----------------------------------------------------------------------------
@app.post("/api/lab/run")
def lab_run():
    tmp = Path(tempfile.mkdtemp(prefix="ledgerly-lab-"))
    store = None
    try:
        store = Store(tmp / "lab.db")
        live = S.store.get_policy()
        store.set_policy({**live, "demo_pacing_ms": 0, "ai_engine": live["ai_engine"]})
        results = []
        for m in _manifest():
            src = SAMPLES_DIR / m["file"]
            run_id = store.create_run(source="lab", filename=m["file"], file_path=str(src), sample_id=m["id"])
            t0 = time.perf_counter()
            try:
                res = process(store, run_id, str(src), m["file"])
                d = res["decision"]
                actual, headline, engine = d["status"], d["headline"], res.get("engine")
                failing = [c["id"] for c in res["checks"] if c["status"] == "fail"]
            except Exception as e:  # pragma: no cover
                actual, headline, engine, failing = "ERROR", f"{type(e).__name__}: {e}", None, []
            results.append({"id": m["id"], "title": m["title"], "tag": m["tag"], "expected": m["expected"],
                            "actual": actual, "pass": actual == m["expected"], "headline": headline,
                            "failing_checks": failing, "engine": engine,
                            "ms": int((time.perf_counter() - t0) * 1000)})
        return {"passed": sum(r["pass"] for r in results), "total": len(results), "results": results,
                "policy": live, "ran_at": now_iso()}
    finally:
        if store is not None:
            store.close()
        shutil.rmtree(tmp, ignore_errors=True)


# ----------------------------------------------------------------------------
# Static UI
# ----------------------------------------------------------------------------
@app.exception_handler(HTTPException)
async def http_error(_, exc: HTTPException):
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)


@app.middleware("http")
async def no_cache_static(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/") or request.url.path == "/":
        response.headers["Cache-Control"] = "no-cache"
    return response


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/{path:path}", include_in_schema=False)
def spa(path: str):
    return FileResponse(STATIC_DIR / "index.html")
