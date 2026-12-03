"""Extraction accuracy on every vendor layout (local engine)."""
import pytest

from app.pipeline.document import ocr_status, read_document
from app.pipeline.extract_local import LocalExtractor, to_invoice

from .conftest import SAMPLE

EXPECTED = {
    "happy": dict(invoice_number="SOS/2026/1142", invoice_date="2026-11-25", po_reference="PO-4501", total=79060.0,
                  vendor_gstin="29AAKCS7314M1ZQ", lines=3),
    "split-ok": dict(invoice_number="TN/26-27/1046", invoice_date="2026-11-24", po_reference="PO-4502", total=601328.0, lines=2),
    "duplicate": dict(invoice_number="GLF-2026-457", invoice_date="2026-11-03", service_period="October 2026", total=232460.0),
    "bank-fraud": dict(invoice_number="APX/2026-27/1186", invoice_date="2026-11-21", total=256886.0),
    "variance": dict(invoice_number="BLS/1123/26", po_reference="4506", total=302400.0, lines=2),
    "missing": dict(invoice_number=None, invoice_date=None, po_reference="PO-4508", total=239400.0),
    "unknown": dict(invoice_number="QF-0091", po_reference=None, total=56640.0),
}


def extract(sample_id):
    data = SAMPLE[sample_id].read_bytes()
    doc = read_document(data, SAMPLE[sample_id].name)
    raw = LocalExtractor(doc).extract()
    return doc, raw, to_invoice(raw)


@pytest.mark.parametrize("sample_id", EXPECTED)
def test_text_pdf_fields(sample_id):
    doc, raw, inv = extract(sample_id)
    assert doc.kind == "text-pdf" and not doc.ocr_used
    exp = dict(EXPECTED[sample_id])
    lines = exp.pop("lines", None)
    for k, v in exp.items():
        assert inv[k] == v, f"{sample_id}.{k}: {inv[k]!r} != {v!r}"
    if lines is not None:
        assert len(inv["line_items"]) == lines
    # every line item is self-verifying
    for li in inv["line_items"]:
        assert abs(li["quantity"] * li["unit_price"] - li["amount"]) <= 1


def test_bank_change_notice_and_account_are_extracted():
    _, _, inv = extract("bank-fraud")
    assert inv["bank"]["account_number"] == "019861900004521"
    assert inv["bank"]["ifsc"] == "YESB0000198"
    assert any("changed" in n.lower() for n in inv["notices"])


def test_tax_lines_intra_vs_inter_state():
    _, _, intra = extract("happy")
    _, _, inter = extract("split-ok")
    assert {t["type"] for t in intra["tax_lines"]} == {"CGST", "SGST"}
    assert {t["type"] for t in inter["tax_lines"]} == {"IGST"}


@pytest.mark.skipif(ocr_status().startswith("unavailable"), reason="no local OCR engine on this host")
def test_scanned_invoice_via_ocr():
    doc, raw, inv = extract("scanned")
    assert doc.kind == "scanned-pdf" and doc.ocr_used
    assert inv["vendor_gstin"] == "29BQXPK4417L1Z0"          # repaired by checksum
    assert inv["invoice_number"] == "KPS/112"
    assert inv["invoice_date"] == "2026-11-24"
    assert inv["po_reference"] is None
    assert inv["prices_include_tax"] is True
    assert inv["total"] == 105610.0
    assert inv["subtotal"] == 89500.0                         # back-calculated ex-GST
    assert len(inv["line_items"]) == 2
    assert raw["fields"]["total"]["confidence"] >= 0.9        # corroborated by amount in words
