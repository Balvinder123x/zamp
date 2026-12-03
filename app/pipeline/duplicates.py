"""Stage: Duplicates — has this invoice (or a disguised copy of it) already been paid or queued?

Naive rules fail in both directions:
  * exact invoice-number match misses re-sent copies with a reformatted number
    ("GLF/2026/0457" vs "GLF-2026-457"), and
  * "same vendor + same amount" false-alarms on every monthly retainer.

So each prior invoice from the vendor is scored on independent signals:
  normalised number equal (+0.60) · number within one edit (+0.30) · same total (+0.25)
  same service period (+0.25) · *different* explicit service period (−0.40) · dates ≤ 7 days apart (+0.10)
Identical file bytes are an immediate duplicate. ≥ 0.80 → duplicate (reject); 0.50–0.80 → possible (hold).
"""
from __future__ import annotations

import re

from ..util import days_between, fmt_inr, money_close, normalize_invoice_number
from .models import Check, hold, note, passed, reject

STAGE = "duplicates"


def _period_key(s: str | None) -> str | None:
    if not s:
        return None
    m = re.search(r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*[-']?\s*(\d{2,4})", s.lower())
    if not m:
        return s.strip().lower()
    yr = m.group(2)[-2:]
    return f"{m.group(1)}-{yr}"


def _edit_distance(a: str, b: str) -> int:
    from rapidfuzz.distance import Levenshtein
    return Levenshtein.distance(a, b)


def score_pair(inv: dict, prior: dict) -> tuple[float, list[str]]:
    signals, score = [], 0.0
    n1, n2 = normalize_invoice_number(inv.get("invoice_number")), prior.get("invoice_number_norm") or ""
    if n1 and n1 == n2:
        score += 0.60
        signals.append(f"invoice number {inv['invoice_number']} ≡ {prior['invoice_number']} after normalisation")
    elif n1 and n2 and _edit_distance(n1, n2) == 1 and len(n1) >= 5:
        score += 0.30
        signals.append(f"invoice number one character away ({inv['invoice_number']} vs {prior['invoice_number']})")
    if money_close(inv.get("total"), prior.get("total_amount"), 1.0):
        score += 0.25
        signals.append(f"same total {fmt_inr(inv['total'])}")
    p1, p2 = _period_key(inv.get("service_period")), _period_key(prior.get("service_period"))
    if p1 and p2:
        if p1 == p2:
            score += 0.25
            signals.append(f"same service period ({inv['service_period']})")
        else:
            score -= 0.40
            signals.append(f"different service period ({inv['service_period']} vs {prior['service_period']}) — recurring, not a copy")
    gap = days_between(prior.get("invoice_date"), inv.get("invoice_date"))
    if gap is not None and abs(gap) <= 7:
        score += 0.10
        signals.append(f"invoice dates {abs(gap)} day(s) apart")
    return round(score, 2), signals


def run(inv: dict, store, vendor: dict | None, file_hash: str, run_id: str, policy: dict) -> list[Check]:
    out: list[Check] = []
    total = inv.get("total") or 0.0

    # 1) identical file already submitted
    same = store.q("SELECT run_id, created_at, final_status, filename FROM runs WHERE file_hash = ? AND run_id != ? "
                   "AND status = 'completed' ORDER BY created_at", (file_hash, run_id))
    live = [r for r in same if r["final_status"] in ("APPROVED", "ON_HOLD")]
    if live:
        r = live[0]
        out.append(reject("DUPLICATE_FILE", STAGE, "Not a re-submitted file",
                          f"This exact file was already processed in {r['run_id']} ({r['final_status']}). "
                          f"Re-submission blocked.", "duplicate", value_at_risk=total, original_run=r["run_id"]))
        return out
    if same:
        out.append(note("DUPLICATE_FILE", STAGE, "Not a re-submitted file",
                        f"Same file was processed before in {same[-1]['run_id']} and {same[-1]['final_status']}; re-evaluated."))
    else:
        out.append(passed("DUPLICATE_FILE", STAGE, "Not a re-submitted file", "File fingerprint (SHA-256) is new."))

    if vendor is None:
        return out

    # 2) prior invoices: posted/paid ledger + invoices currently on hold
    priors = [dict(r, origin="ledger") for r in store.ledger_for_vendor(vendor["vendor_id"])]
    pending = store.q("SELECT run_id, invoice_number, invoice_number_norm, invoice_date, total AS total_amount, "
                      "result_json FROM runs WHERE vendor_id = ? AND run_id != ? AND status = 'completed' "
                      "AND final_status = 'ON_HOLD'", (vendor["vendor_id"], run_id))
    import json
    for p in pending:
        res = json.loads(p.pop("result_json") or "{}")
        p["service_period"] = (res.get("invoice") or {}).get("service_period")
        p["origin"] = "pending"
        p["status"] = "ON HOLD"
        priors.append(p)

    window = policy["duplicate_window_days"]
    scored = []
    for p in priors:
        gap = days_between(p.get("invoice_date"), inv.get("invoice_date"))
        same_number = normalize_invoice_number(inv.get("invoice_number")) == (p.get("invoice_number_norm") or "")
        if gap is not None and abs(gap) > window and not same_number:
            continue
        s, sig = score_pair(inv, p)
        scored.append((s, sig, p))
    scored.sort(key=lambda t: -t[0])
    compared = len(scored)

    if scored and scored[0][0] >= 0.80:
        s, sig, p = scored[0]
        where = (f"paid/posted on {p.get('posted_at') or p.get('invoice_date')} as ledger entry {p.get('ledger_id')}"
                 if p["origin"] == "ledger" else f"already on hold in {p['run_id']}")
        out.append(reject("DUPLICATE_INVOICE", STAGE, "Not a duplicate invoice",
                          f"Duplicate of {p['invoice_number']} ({where}). Evidence: " + "; ".join(sig) +
                          f". Match score {s:.2f}.", "duplicate", value_at_risk=total, score=s, signals=sig,
                          original=p.get("ledger_id") or p.get("run_id")))
    elif scored and scored[0][0] >= 0.50:
        s, sig, p = scored[0]
        out.append(hold("DUPLICATE_INVOICE", STAGE, "Not a duplicate invoice",
                        f"Possible duplicate of {p['invoice_number']} (score {s:.2f}): " + "; ".join(sig) +
                        ". Needs a human to confirm before payment.", "duplicate", value_at_risk=total, score=s,
                        signals=sig))
    else:
        detail = f"Compared against {compared} prior invoice(s) from this vendor in the last {window} days; no match."
        if scored and scored[0][1]:
            detail += f" Closest: {scored[0][2]['invoice_number']} (score {scored[0][0]:.2f} — " + "; ".join(scored[0][1]) + ")."
        out.append(passed("DUPLICATE_INVOICE", STAGE, "Not a duplicate invoice", detail,
                          closest=[{"invoice": x[2]["invoice_number"], "score": x[0], "signals": x[1]} for x in scored[:3]]))
    return out
