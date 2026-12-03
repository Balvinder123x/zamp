"""Pipeline orchestrator: runs the stages, streams events, persists the result.

    intake → read → extract → validate → vendor → duplicates → po_match → decide → act

Each stage emits `stage_start`, any number of `log` events and `stage_end` into the
run_events table; the UI's live view tails that table over Server-Sent Events, so
what you watch is the real execution, not an animation.
"""
from __future__ import annotations

import hashlib
import json
import logging
import queue
import threading
import time
import traceback
from datetime import date
from pathlib import Path

from ..util import fmt_inr, normalize_invoice_number
from . import decide as decide_mod
from . import duplicates, po_match, validate, vendor as vendor_mod
from .document import read_document
from .extract_claude import ClaudeExtractor, claude_configured
from .extract_local import LocalExtractor, to_invoice
from .models import Check

log = logging.getLogger("ledgerly.runner")

STAGES = [
    ("intake", "Receive & fingerprint"),
    ("read", "Read document"),
    ("extract", "Extract fields"),
    ("validate", "Validate invoice"),
    ("vendor", "Verify vendor & bank"),
    ("duplicates", "Duplicate detection"),
    ("po_match", "PO & receipt match"),
    ("decide", "Decide & route"),
    ("act", "Act on decision"),
]


class StageTimer:
    def __init__(self, store, run_id, stage, label, pacing_ms):
        self.store, self.run_id, self.stage, self.label, self.pacing = store, run_id, stage, label, pacing_ms / 1000

    def __enter__(self):
        self.t0 = time.perf_counter()
        self.store.add_event(self.run_id, self.stage, "stage_start", "running", self.label)
        return self

    def log(self, message, data=None, status="info"):
        self.store.add_event(self.run_id, self.stage, "log", status, message, data)

    def done(self, status, message, data=None):
        elapsed = time.perf_counter() - self.t0
        if elapsed < self.pacing:
            time.sleep(self.pacing - elapsed)
        ms = int((time.perf_counter() - self.t0) * 1000)
        payload = {"ms": ms, **(data or {})}
        self.store.add_event(self.run_id, self.stage, "stage_end", status, message, payload)
        self.ms = ms

    def __exit__(self, exc_type, exc, tb):
        return False


def _stage_status(checks: list[Check]) -> str:
    if any(c.effect == "reject" for c in checks):
        return "fail"
    if any(c.effect == "hold" for c in checks):
        return "warn"
    if any(c.effect == "note" for c in checks):
        return "note"
    return "pass"


def _check_events(st: StageTimer, checks: list[Check]):
    for c in checks:
        st.log(f"{c.title}: {c.message}", c.to_dict(), status=c.status)


def process(store, run_id: str, file_path: str, filename: str, today: date | None = None) -> dict:
    policy = store.get_policy()
    pacing = policy["demo_pacing_ms"]
    t_start = time.perf_counter()
    store.update("runs", "run_id", run_id, {"status": "running"})
    result: dict = {"stages": {}}
    all_checks: list[Check] = []
    data = Path(file_path).read_bytes()

    # 1. Intake -------------------------------------------------------------
    with StageTimer(store, run_id, "intake", "Receive & fingerprint", pacing) as st:
        sha = hashlib.sha256(data).hexdigest()
        kind = "PDF" if data[:4] == b"%PDF" else "image"
        st.log(f"Received '{filename}' ({len(data) / 1024:.1f} KB, {kind}).")
        st.log(f"SHA-256 fingerprint {sha[:16]}… recorded for duplicate-file detection.")
        store.update("runs", "run_id", run_id, {"file_hash": sha})
        st.done("pass", f"{kind}, {len(data) / 1024:.1f} KB", {"sha256": sha, "bytes": len(data)})

    # 2. Read ---------------------------------------------------------------
    with StageTimer(store, run_id, "read", "Read document", pacing) as st:
        doc = read_document(data, filename)
        if doc.ocr_used:
            st.log(f"No text layer — scanned document. Ran OCR ({doc.ocr_engine}).", status="warn")
        else:
            st.log("Machine-readable PDF — using the embedded text layer (no OCR needed).")
        st.log(f"Reconstructed layout: {len(doc.rows)} visual rows, {len(doc.cells)} text cells.",
               {"text": doc.text[:6000]})
        for w in doc.warnings:
            st.log(w, status="warn")
        status = "warn" if doc.ocr_used else "pass"
        if not doc.cells:
            status = "fail"
        st.done(status, f"{doc.kind}{' · OCR: ' + doc.ocr_engine if doc.ocr_used else ''} · {len(doc.rows)} rows",
                doc.stats())
        result["document"] = doc.stats()
        result["document"]["text"] = doc.text

    # 3. Extract ------------------------------------------------------------
    with StageTimer(store, run_id, "extract", "Extract fields", pacing) as st:
        engine_pref = policy["ai_engine"]
        raw, engine, usage = None, "local-rules", None
        local_raw = LocalExtractor(doc).extract() if doc.cells else None
        if engine_pref in ("auto", "claude") and claude_configured():
            st.log("Sending the original document to Claude for structured extraction (vision + schema-constrained JSON).")
            try:
                ce = ClaudeExtractor(data, filename, doc.text)
                raw = ce.extract()
                engine, usage = "claude", getattr(ce, "usage", None)
                st.log(f"Claude returned structured fields ({usage['input_tokens'] if usage else '?'} in / "
                       f"{usage['output_tokens'] if usage else '?'} out tokens).", usage)
                if local_raw:
                    lt = (local_raw["fields"].get("total") or {}).get("value")
                    ct = (raw["fields"].get("total") or {}).get("value")
                    agree = lt is not None and ct is not None and abs(float(lt) - float(ct)) <= 1
                    st.log(f"Cross-check vs local reader: totals {'agree' if agree else 'DISAGREE'} "
                           f"({fmt_inr(ct)} vs {fmt_inr(lt)}).", status="pass" if agree else "warn")
            except Exception as e:  # network, auth, refusal, schema… never stop the line
                st.log(f"Claude extraction unavailable ({type(e).__name__}: {str(e)[:160]}). "
                       f"Falling back to the local engine.", status="warn")
                raw = None
        elif engine_pref == "claude":
            st.log("Claude selected but no API key configured — using the local engine.", status="warn")
        if raw is None:
            raw = local_raw or {"fields": {}, "line_items": [], "tax_lines": [], "tax_total": None,
                                "prices_include_tax": False, "currency": "INR", "notices": []}
            st.log("Local engine: label synonyms + layout geometry; line items accepted only where qty × rate = amount.")
        inv = to_invoice(raw)
        fields = raw["fields"]
        found = {k: v for k, v in fields.items() if v}
        for k in ("vendor_name", "invoice_number", "invoice_date", "po_reference", "total"):
            fv = fields.get(k)
            if fv:
                st.log(f"{k.replace('_', ' ').title()}: {fv['value']}  ({fv['confidence']:.0%}, {fv['source']})",
                       {"field": k, **fv})
            else:
                st.log(f"{k.replace('_', ' ').title()}: not found on document", status="warn")
        st.log(f"{len(inv['line_items'])} line item(s), {len(inv['tax_lines'])} tax line(s)"
               + (", prices GST-inclusive" if inv["prices_include_tax"] else "") + ".")
        if inv["notices"]:
            st.log("Notice on invoice: " + " ".join(inv["notices"]), status="warn")
        low = [k for k, v in found.items() if v["confidence"] < policy["extraction_min_confidence"]]
        st.done("warn" if low or not inv.get("invoice_number") else "pass",
                f"{engine} · {len(found)} fields · {len(inv['line_items'])} lines", {"engine": engine})
        store.update("runs", "run_id", run_id, {
            "engine": engine, "invoice_number": inv.get("invoice_number"),
            "invoice_number_norm": normalize_invoice_number(inv.get("invoice_number")),
            "invoice_date": inv.get("invoice_date"), "total": inv.get("total"), "vendor_name": inv.get("vendor_name")})
        result.update({"invoice": inv, "fields": fields, "engine": engine, "usage": usage})

    # 4. Validate -----------------------------------------------------------
    with StageTimer(store, run_id, "validate", "Validate invoice", pacing) as st:
        checks = validate.run(inv, fields, policy, today)
        _check_events(st, checks)
        all_checks += checks
        st.done(_stage_status(checks), f"{sum(c.status == 'pass' for c in checks)}/{len(checks)} checks passed")

    # 5. Vendor -------------------------------------------------------------
    with StageTimer(store, run_id, "vendor", "Verify vendor & bank", pacing) as st:
        vendor, method, vconf = vendor_mod.identify(inv, store.vendors())
        checks = vendor_mod.run(inv, store, vendor, method, vconf)
        _check_events(st, checks)
        all_checks += checks
        if vendor:
            store.update("runs", "run_id", run_id, {"vendor_id": vendor["vendor_id"], "vendor_name": vendor["legal_name"]})
        st.done(_stage_status(checks), vendor["legal_name"] if vendor else "Vendor not in master")
        result["vendor"] = {k: vendor[k] for k in ("vendor_id", "legal_name", "gstin", "status", "bank_name",
                                                   "payment_terms_days", "email", "phone")} if vendor else None

    # 6. Duplicates ---------------------------------------------------------
    with StageTimer(store, run_id, "duplicates", "Duplicate detection", pacing) as st:
        checks = duplicates.run(inv, store, vendor, sha, run_id, policy)
        _check_events(st, checks)
        all_checks += checks
        st.done(_stage_status(checks), "Duplicate found" if _stage_status(checks) in ("fail", "warn") else "No duplicate")

    # 7. PO match -------------------------------------------------------------
    with StageTimer(store, run_id, "po_match", "PO & receipt match", pacing) as st:
        if vendor is None:
            checks, po_ctx = [], {"po": None, "allocations": []}
            st.log("Skipped — cannot match POs for an unidentified vendor.", status="skip")
        else:
            checks, po_ctx = po_match.run(inv, store, vendor, policy)
            if po_ctx.get("candidates"):
                st.log("PO inference candidates: " + ", ".join(f"{c['po_number']} {c['confidence']:.0%}"
                                                              for c in po_ctx["candidates"]), {"candidates": po_ctx["candidates"]})
        _check_events(st, checks)
        all_checks += checks
        po = po_ctx.get("po")
        if po:
            store.update("runs", "run_id", run_id, {"po_number": po["po_number"]})
        st.done(_stage_status(checks) if checks else "skip",
                f"{po['po_number']} ({po_ctx.get('method')})" if po else "No PO matched")
        result["po"] = ({k: po[k] for k in ("po_number", "vendor_id", "po_date", "status", "requester", "department",
                                            "description", "value", "lines")} if po else None)
        result["po_match"] = {"method": po_ctx.get("method"), "candidates": po_ctx.get("candidates"),
                              "lines": po_ctx.get("line_rows"), "allocations": po_ctx.get("allocations")}

    # 8. Decide -------------------------------------------------------------
    with StageTimer(store, run_id, "decide", "Decide & route", pacing) as st:
        limit_check = decide_mod.approval_limit_check(inv, policy)
        st.log(f"{limit_check.title}: {limit_check.message}", limit_check.to_dict(), status=limit_check.status)
        all_checks.append(limit_check)
        decision = decide_mod.decide(all_checks, inv, vendor, po_ctx)
        comms = decide_mod.draft_communications(decision, all_checks, inv, vendor, po_ctx)
        st.log(decision["headline"], {"decision": decision["status"]},
               status={"APPROVED": "pass", "ON_HOLD": "warn", "REJECTED": "fail"}[decision["status"]])
        for r in decision["reasons"]:
            st.log(f"Because: {r['message']}", status="fail" if r["effect"] == "reject" else "warn")
        st.log(f"Routed to: {decision['route_to']}")
        st.done({"APPROVED": "pass", "ON_HOLD": "warn", "REJECTED": "fail"}[decision["status"]], decision["headline"])

    # 9. Act ----------------------------------------------------------------
    with StageTimer(store, run_id, "act", "Act on decision", pacing) as st:
        actions = []
        erp = None
        if decision["status"] == "APPROVED" and vendor:
            ledger_id = store.post_to_ledger(run_id, inv, vendor["vendor_id"], po["po_number"] if po else None,
                                             po_ctx.get("allocations", []), sha)
            erp = build_erp_payload(run_id, ledger_id, inv, vendor, po, decision)
            export = store.dir / "exports" / f"{run_id}.json"
            export.write_text(json.dumps(erp, indent=2), encoding="utf-8")
            actions.append(f"Posted to AP ledger as {ledger_id}; PO balance updated")
            actions.append(f"ERP posting file written: exports/{export.name}")
            actions.append(f"Payment of {fmt_inr(inv.get('total'))} scheduled for {decision['payment']['scheduled_for']} "
                           f"to verified account {decision['payment']['account']}")
            store.audit(run_id, "ledgerly", "auto_approved", decision["headline"])
        else:
            actions.append("Payment blocked — invoice not posted")
            store.audit(run_id, "ledgerly", decision["status"].lower(), decision["headline"])
        for c in comms:
            oid = store.queue_email(run_id, c["audience"], c["to"], c["subject"], c["body"])
            c["outbox_id"] = oid
            actions.append(f"Drafted {'vendor' if c['audience'] == 'vendor' else 'internal'} email: “{c['subject']}” (outbox #{oid})")
        for a in actions:
            st.log(a)
        st.done("pass", f"{len(actions)} action(s) taken")

    duration = int((time.perf_counter() - t_start) * 1000)
    result.update({
        "checks": [c.to_dict() for c in all_checks],
        "decision": decision,
        "communications": comms,
        "actions": actions,
        "erp_payload": erp,
    })
    store.update("runs", "run_id", run_id, {
        "status": "completed", "decision": decision["status"], "final_status": decision["status"],
        "headline": decision["headline"], "route_to": decision["route_to"], "duration_ms": duration,
        "value_protected": decision["value_protected"], "result_json": json.dumps(result, default=str)})
    store.add_event(run_id, "run", "run_end", decision["status"], decision["headline"], {"duration_ms": duration})
    return result


def build_erp_payload(run_id, ledger_id, inv, vendor, po, decision) -> dict:
    taxes = {}
    for t in inv.get("tax_lines") or []:
        taxes[t["type"].lower()] = round(taxes.get(t["type"].lower(), 0) + (t["amount"] or 0), 2)
    return {
        "document_type": "AP_INVOICE", "source_run": run_id, "ledger_id": ledger_id,
        "vendor_id": vendor["vendor_id"], "vendor_gstin": vendor["gstin"],
        "invoice_number": inv.get("invoice_number"), "invoice_date": inv.get("invoice_date"),
        "po_number": po["po_number"] if po else None, "currency": inv.get("currency", "INR"),
        "taxable_amount": inv.get("subtotal"), "tax": taxes, "total": inv.get("total"),
        "lines": [{"description": li["description"], "quantity": li["quantity"], "unit_price": li["unit_price"],
                   "amount": li["amount"]} for li in inv.get("line_items") or []],
        "payment": decision["payment"],
        "notes": [n["message"] for n in decision["notes"]],
    }


def fail_run(store, run_id: str, err: Exception) -> None:
    tb = traceback.format_exc()
    log.error("Run %s failed: %s", run_id, tb)
    store.add_event(run_id, "run", "log", "fail", f"Processing error: {type(err).__name__}: {err}")
    store.update("runs", "run_id", run_id, {
        "status": "failed", "decision": "ERROR", "final_status": "ON_HOLD",
        "headline": "Could not process automatically — sent to AP Team for manual handling",
        "route_to": "AP Team", "error": f"{type(err).__name__}: {err}"})
    store.add_event(run_id, "run", "run_end", "ERROR", "Processing failed — routed for manual handling")


class Worker:
    """Single background worker: invoices are processed one at a time, in arrival order."""

    def __init__(self, store):
        self.store = store
        self.q: queue.Queue = queue.Queue()
        self.thread = threading.Thread(target=self._loop, daemon=True, name="ledgerly-worker")
        self.thread.start()

    def submit(self, run_id: str, file_path: str, filename: str) -> None:
        self.q.put((run_id, file_path, filename))

    def pending(self) -> int:
        return self.q.qsize()

    def _loop(self):
        while True:
            run_id, path, name = self.q.get()
            try:
                process(self.store, run_id, path, name)
            except Exception as e:  # never let one bad file kill the worker
                fail_run(self.store, run_id, e)
            finally:
                self.q.task_done()
