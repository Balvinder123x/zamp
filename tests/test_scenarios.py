"""End-to-end decisions: every prepared scenario, plus policy-driven and stateful behaviour."""
import pytest

from app.pipeline.document import ocr_status

from .conftest import MANIFEST, failing, run_sample

OCR = not ocr_status().startswith("unavailable")


def test_all_scenarios_in_manifest_order(store):
    for m in MANIFEST:
        if m["id"] == "scanned" and not OCR:
            continue
        res = run_sample(store, m["id"])
        assert res["decision"]["status"] == m["expected"], (m["id"], res["decision"]["headline"])


def test_happy_path_posts_to_ledger_and_schedules_payment(store):
    res = run_sample(store, "happy")
    d = res["decision"]
    assert d["status"] == "APPROVED" and not failing(res)
    assert d["payment"]["account"].endswith("5678")           # pays the account on file
    assert res["erp_payload"]["po_number"] == "PO-4501"
    assert store.scalar("SELECT COUNT(*) FROM ledger WHERE invoice_number = 'SOS/2026/1142'") == 1


def test_same_invoice_twice_is_caught(store):
    assert run_sample(store, "happy")["decision"]["status"] == "APPROVED"
    second = run_sample(store, "happy")
    assert second["decision"]["status"] == "REJECTED"
    assert "DUPLICATE_INVOICE" in failing(second) or "DUPLICATE_FILE" in failing(second)


def test_split_po_overbilling_reports_exact_excess(store):
    res = run_sample(store, "split-over")      # PO-4502: 20 ordered, 12 billed before; invoice bills 10
    assert res["decision"]["status"] == "ON_HOLD"
    assert {"QTY_MATCH", "GRN_MATCH"} <= failing(res)
    qty = next(c for c in res["checks"] if c["id"] == "QTY_MATCH")
    assert "already billed 12" in qty["message"] and "2 over" in qty["message"]
    assert res["decision"]["route_to"].startswith("Procurement")


def test_split_po_partial_then_overbilling(store):
    assert run_sample(store, "split-ok")["decision"]["status"] == "APPROVED"   # 12 + 8 = 20 of 20
    res = run_sample(store, "split-over")
    qty = next(c for c in res["checks"] if c["id"] == "QTY_MATCH")
    assert "already billed 20" in qty["message"] and "10 over" in qty["message"]


def test_disguised_duplicate_rejected_with_evidence(store):
    res = run_sample(store, "duplicate")
    d = res["decision"]
    assert d["status"] == "REJECTED"
    dup = next(c for c in res["checks"] if c["id"] == "DUPLICATE_INVOICE")
    assert dup["data"]["original"] == "LED-0003" and dup["data"]["score"] >= 0.8
    assert any(c["audience"] == "vendor" for c in res["communications"])


def test_recurring_invoice_same_amount_is_not_a_duplicate(store):
    res = run_sample(store, "recurring")
    assert res["decision"]["status"] == "APPROVED"
    assert "DUPLICATE_INVOICE" not in failing(res)


def test_bank_change_blocks_payment_and_routes_to_treasury(store):
    res = run_sample(store, "bank-fraud")
    d = res["decision"]
    assert d["status"] == "ON_HOLD" and failing(res) == {"BANK_MATCH"}   # everything else is perfect
    assert d["route_to"] == "Treasury & Fraud Desk"
    assert d["value_protected"] == res["invoice"]["total"]
    assert any("phone number held in the vendor master" in a for a in d["next_actions"])
    assert all(c["audience"] == "internal" for c in res["communications"])   # never reply to the fraudster


@pytest.mark.skipif(not OCR, reason="no local OCR engine on this host")
def test_scanned_no_po_is_inferred_and_compared_ex_gst(store):
    res = run_sample(store, "scanned")
    assert res["decision"]["status"] == "APPROVED"
    assert res["po"]["po_number"] == "PO-4505" and res["po_match"]["method"] == "inferred"
    price = next(c for c in res["checks"] if c["id"] == "PRICE_MATCH")
    assert price["status"] == "pass"


def test_price_variance_follows_policy(store):
    assert run_sample(store, "variance")["decision"]["status"] == "APPROVED"     # +1.19% within 2%
    store.set_policy({"price_tolerance_pct": 1.0})
    store.reset_demo()
    store.set_policy({"price_tolerance_pct": 1.0, "demo_pacing_ms": 0, "ai_engine": "local"})
    res = run_sample(store, "variance")
    assert res["decision"]["status"] == "ON_HOLD" and "PRICE_MATCH" in failing(res)


def test_approval_limit_holds_even_perfect_invoice(store):
    store.set_policy({"auto_approve_limit": 50000})
    res = run_sample(store, "happy")
    assert res["decision"]["status"] == "ON_HOLD"
    assert failing(res) == {"APPROVAL_LIMIT"} and res["decision"]["route_to"] == "Finance Controller"


def test_three_way_match_holds_unreceived_goods(store):
    store.execute("UPDATE goods_receipts SET qty_received = 150 WHERE po_number = 'PO-4501' AND line_no = 1")
    res = run_sample(store, "happy")
    assert res["decision"]["status"] == "ON_HOLD" and "GRN_MATCH" in failing(res)
    store.set_policy({"require_goods_receipt": False})
    store.execute("DELETE FROM ledger WHERE source = 'ledgerly'")
    store.execute("UPDATE runs SET final_status = 'SUPERSEDED'")
    assert run_sample(store, "happy")["decision"]["status"] == "APPROVED"


def test_missing_fields_returned_to_vendor_with_email(store):
    res = run_sample(store, "missing")
    assert res["decision"]["headline"].startswith("Returned to vendor")
    mail = next(c for c in res["communications"] if c["audience"] == "vendor")
    assert "invoice number" in mail["body"] and "invoice date" in mail["body"]


def test_blocked_and_unknown_vendors_rejected(store):
    assert "VENDOR_ACTIVE" in failing(run_sample(store, "blocked"))
    assert "VENDOR_KNOWN" in failing(run_sample(store, "unknown"))
