"""Rule-level tests on hand-built invoices (no PDFs) — each rule in isolation."""
from datetime import date

from app.pipeline import duplicates, validate
from app.pipeline.decide import decide
from app.pipeline.models import hold, note, passed, reject

POLICY = {"extraction_min_confidence": 0.7, "stale_invoice_days": 180}


def base_invoice(**kw):
    inv = {
        "vendor_name": "Sharma Office Supplies Pvt. Ltd.", "vendor_gstin": "29AAKCS7314M1ZQ",
        "buyer_gstin": "29AAHCB4821K1ZG", "invoice_number": "SOS/1", "invoice_date": "2026-11-25",
        "line_items": [{"description": "Paper", "quantity": 10, "unit_price": 100.0, "amount": 1000.0}],
        "tax_lines": [{"type": "CGST", "rate": 9, "amount": 90.0}, {"type": "SGST", "rate": 9, "amount": 90.0}],
        "subtotal": 1000.0, "tax_total": 180.0, "total": 1180.0, "prices_include_tax": False, "currency": "INR",
        "amount_in_words": None,
    }
    inv.update(kw)
    return inv


def run_validate(inv, fields=None):
    return {c.id: c for c in validate.run(inv, fields or {}, POLICY, today=date(2026, 11, 30))}


def test_clean_invoice_passes_validation():
    checks = run_validate(base_invoice())
    assert all(c.status in ("pass", "skip") for c in checks.values()), [c.message for c in checks.values() if c.status != "pass"]


def test_totals_that_do_not_add_up_are_held():
    c = run_validate(base_invoice(total=1280.0))["TOTAL_ARITHMETIC"]
    assert c.effect == "hold"


def test_amount_in_words_mismatch_signals_tampering():
    inv = base_invoice(amount_in_words={"text": "Rupees Eleven Hundred Only", "value": 1100.0})
    assert run_validate(inv)["AMOUNT_IN_WORDS"].effect == "hold"


def test_igst_on_intra_state_supply_is_wrong_tax_type():
    inv = base_invoice(tax_lines=[{"type": "IGST", "rate": 18, "amount": 180.0}])
    c = run_validate(inv)["TAX_TYPE"]
    assert c.effect == "hold" and c.route == "tax"


def test_future_dated_invoice_is_held():
    assert run_validate(base_invoice(invoice_date="2027-01-15"))["INVOICE_DATE"].effect == "hold"


def test_invalid_gstin_checksum_is_held():
    assert run_validate(base_invoice(vendor_gstin="29AAKCS7314M1ZX"))["GSTIN_VALID"].effect == "hold"


def test_invoice_addressed_to_another_company_is_held():
    assert run_validate(base_invoice(buyer_gstin="27AAPFU0939F1ZV"))["BILLED_TO_US"].effect == "hold"


def test_low_confidence_critical_field_is_held():
    fields = {"total": {"value": 1180.0, "confidence": 0.4, "source": "derived"}}
    assert run_validate(base_invoice(), fields)["EXTRACTION_CONFIDENCE"].effect == "hold"


def test_non_invoice_document_is_rejected_to_ap():
    inv = base_invoice(invoice_number=None, total=None, vendor_gstin=None, line_items=[], tax_lines=[])
    c = run_validate(inv)["NOT_AN_INVOICE"]
    assert c.effect == "reject" and c.route == "ap"


def test_duplicate_scoring_signals():
    inv = {"invoice_number": "GLF-2026-457", "total": 232460.0, "service_period": "October 2026", "invoice_date": "2026-11-03"}
    prior = {"invoice_number": "GLF/2026/0457", "invoice_number_norm": "GLF2026457", "total_amount": 232460.0,
             "service_period": "October 2026", "invoice_date": "2026-11-03"}
    score, _ = duplicates.score_pair(inv, prior)
    assert score >= 0.8
    recurring = dict(inv, invoice_number="GLF/2026/0502", service_period="November 2026", invoice_date="2026-11-30")
    assert duplicates.score_pair(recurring, prior)[0] < 0.5
    typo = dict(inv, invoice_number="GLF-2026-458", service_period=None)
    assert 0.5 <= duplicates.score_pair(typo, dict(prior, service_period=None))[0] < 0.8   # possible duplicate → hold


def test_decision_is_worst_effect_and_routes_by_priority():
    checks = [passed("A", "x", "A", "ok"), note("B", "x", "B", "fyi"),
              hold("C", "x", "C", "price", "procurement"), hold("D", "x", "D", "bank", "fraud", value_at_risk=500)]
    d = decide(checks, {"total": 1000}, None, {"po": None})
    assert d["status"] == "ON_HOLD" and d["route_to"] == "Treasury & Fraud Desk" and d["value_protected"] == 500
    d2 = decide(checks + [reject("E", "x", "E", "dup", "duplicate", value_at_risk=1000)], {"total": 1000}, None, {"po": None})
    assert d2["status"] == "REJECTED"
    assert decide([passed("A", "x", "A", "ok")], {"total": 1}, None, {"po": None})["status"] == "APPROVED"
