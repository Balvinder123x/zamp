"""The Claude path without network: grounding of model output, and graceful fallback."""
from app.pipeline import runner
from app.pipeline.extract_claude import ClaudeExtractor

from .conftest import run_sample


def _field(v, c=0.95):
    return {"value": v, "confidence": c, "evidence": str(v)}


def test_ungrounded_values_are_downweighted():
    page_text = "TAX INVOICE  Invoice No. SOS/2026/1142  Grand Total 79,060.00"
    raw = {
        "fields": {"invoice_number": _field("SOS/2026/1142"), "total": _field(79060.0),
                   "po_reference": _field("PO-9999"),            # hallucinated: not on the page
                   "vendor_name": _field("Sharma"), "bank_account": None},
        "line_items": [{"description": "Paper", "hsn": None, "quantity": 1, "unit_price": 1, "amount": 1, "confidence": 0.9}],
        "tax_lines": [{"type": "CGST", "rate": 9, "amount": 6030.0}, {"type": "SGST", "rate": 9, "amount": None}],
        "prices_include_tax": False, "currency": "INR", "notices": [],
    }
    out = ClaudeExtractor(b"", "x.pdf", page_text)._post_process(raw)
    assert out["fields"]["invoice_number"]["source"] == "claude"
    assert out["fields"]["total"]["source"] == "claude"
    assert out["fields"]["po_reference"]["source"] == "claude-ungrounded"
    assert out["fields"]["po_reference"]["confidence"] < 0.7          # → validation will hold for a human
    assert out["fields"]["bank_account"] is None
    assert len(out["tax_lines"]) == 1                                  # null amounts dropped


def test_api_failure_falls_back_to_local_engine(store, monkeypatch):
    monkeypatch.setattr(runner, "claude_configured", lambda: True)

    def boom(self):
        raise ConnectionError("network unreachable")

    monkeypatch.setattr(ClaudeExtractor, "extract", boom)
    store.set_policy({"ai_engine": "auto"})
    res = run_sample(store, "happy")
    assert res["engine"] == "local-rules"
    assert res["decision"]["status"] == "APPROVED"
    logs = store.q("SELECT message FROM run_events WHERE stage = 'extract'")
    assert any("Falling back to the local engine" in l["message"] for l in logs)
