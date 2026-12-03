"""Stage: Validate — is this a complete, internally consistent, compliant invoice?"""
from __future__ import annotations

from datetime import date

from ..config import BUYER
from ..util import STATE_CODES, days_between, fmt_inr, money_close, validate_gstin
from .models import Check, hold, note, passed, reject, skipped

STAGE = "validate"
GST_SLABS = (0, 0.25, 3, 5, 12, 18, 28)
CRITICAL = ("invoice_number", "invoice_date", "total", "vendor_gstin")


def run(inv: dict, fields: dict, policy: dict, today: date | None = None) -> list[Check]:
    today = today or date.today()
    out: list[Check] = []
    total = inv.get("total")

    # 0. Is this an invoice at all? (a letter, statement or brochure sent to the AP inbox)
    signals = sum(bool(x) for x in (inv.get("invoice_number"), inv.get("total"), inv.get("vendor_gstin"),
                                    inv.get("line_items"), inv.get("tax_lines")))
    if signals < 2:
        out.append(reject("NOT_AN_INVOICE", STAGE, "Recognised as an invoice",
                          "The document has almost none of the features of a tax invoice (number, total, GSTIN, line items, "
                          "tax). It may be a statement, letter or a corrupted scan — an AP analyst should look at it.", "ap"))
        return out

    # 1. Mandatory fields (GST Rule 46 requires number + date on every tax invoice)
    missing = [k for k, label in (("invoice_number", "invoice number"), ("invoice_date", "invoice date")) if not inv.get(k)]
    if missing:
        labels = [{"invoice_number": "invoice number", "invoice_date": "invoice date"}[m] for m in missing]
        out.append(reject("REQUIRED_FIELDS", STAGE, "Mandatory fields present",
                          f"The invoice has no {' and no '.join(labels)}. It cannot be booked or claimed for GST input "
                          f"credit — return it to the vendor for a corrected tax invoice.",
                          "vendor", missing=missing))
    elif total is None:
        out.append(hold("REQUIRED_FIELDS", STAGE, "Mandatory fields present",
                        "No invoice total could be found on the document — an AP analyst must key it in.", "ap",
                        missing=["total"]))
    else:
        out.append(passed("REQUIRED_FIELDS", STAGE, "Mandatory fields present",
                          "Invoice number, date, vendor identity and total are all present."))

    # 2. Extraction confidence on critical fields
    floor = policy["extraction_min_confidence"]
    weak = []
    for k in CRITICAL + (("po_reference",) if inv.get("po_reference") else ()):
        f = fields.get(k)
        if f and f.get("value") is not None and f["confidence"] < floor:
            weak.append(f"{k.replace('_', ' ')} ({f['confidence']:.0%})")
    if weak:
        out.append(hold("EXTRACTION_CONFIDENCE", STAGE, "Read with confidence",
                        f"Low-confidence read on: {', '.join(weak)}. A human should verify these values against the "
                        f"document before money moves.", "ap", weak=weak))
    else:
        out.append(passed("EXTRACTION_CONFIDENCE", STAGE, "Read with confidence",
                          f"All critical fields read above the {floor:.0%} confidence floor."))

    # 3. Arithmetic: line items
    items = inv.get("line_items") or []
    bad_lines = [li for li in items if li.get("quantity") and li.get("unit_price") and li.get("amount") is not None
                 and not money_close(li["quantity"] * li["unit_price"], li["amount"], 1.0, 0.002)]
    if not items:
        out.append(hold("LINE_ARITHMETIC", STAGE, "Line items reconcile",
                        "No itemised lines could be read — the invoice cannot be matched to a PO line by line.", "ap"))
    elif bad_lines:
        out.append(hold("LINE_ARITHMETIC", STAGE, "Line items reconcile",
                        f"{len(bad_lines)} line(s) where quantity × rate ≠ amount — possible typo or tampering.", "ap",
                        lines=[li["description"] for li in bad_lines]))
    else:
        out.append(passed("LINE_ARITHMETIC", STAGE, "Line items reconcile",
                          f"{len(items)} line(s); quantity × rate = amount on every line."))

    # 4. Arithmetic: subtotal / tax / total
    line_sum = round(sum(li.get("amount") or 0 for li in items), 2)
    sub, tax = inv.get("subtotal"), inv.get("tax_total")
    if total is None or not items:
        out.append(skipped("TOTAL_ARITHMETIC", STAGE, "Totals reconcile", "Not enough data to reconcile totals."))
    elif inv.get("prices_include_tax"):
        if money_close(line_sum, total, 1.0):
            msg = f"Prices are GST-inclusive: lines sum to {fmt_inr(line_sum)} = invoice total."
            if sub is not None and tax is not None:
                msg += f" Back-calculated taxable value {fmt_inr(sub)} + GST {fmt_inr(tax)}."
            out.append(passed("TOTAL_ARITHMETIC", STAGE, "Totals reconcile", msg, line_sum=line_sum))
        else:
            out.append(hold("TOTAL_ARITHMETIC", STAGE, "Totals reconcile",
                            f"GST-inclusive lines sum to {fmt_inr(line_sum)} but the total says {fmt_inr(total)}.", "ap"))
    else:
        problems = []
        if sub is not None and not money_close(line_sum, sub, 1.0):
            problems.append(f"lines sum to {fmt_inr(line_sum)} but sub-total is {fmt_inr(sub)}")
        base = sub if sub is not None else line_sum
        if tax is not None and not money_close(base + tax, total, 1.0):
            problems.append(f"sub-total {fmt_inr(base)} + tax {fmt_inr(tax)} = {fmt_inr(base + tax)}, not {fmt_inr(total)}")
        if tax is None and not money_close(base, total, 1.0):
            problems.append(f"no tax lines found and sub-total {fmt_inr(base)} ≠ total {fmt_inr(total)}")
        if problems:
            out.append(hold("TOTAL_ARITHMETIC", STAGE, "Totals reconcile", "; ".join(problems).capitalize() + ".", "ap"))
        else:
            out.append(passed("TOTAL_ARITHMETIC", STAGE, "Totals reconcile",
                              f"{fmt_inr(base)} + tax {fmt_inr(tax or 0)} = {fmt_inr(total)} ✓"))

    # 4b. Amount in words — an independent rendering of the total; a mismatch is a classic tampering sign
    aiw = inv.get("amount_in_words") or {}
    if aiw.get("value") is not None and total is not None:
        if money_close(aiw["value"], total, 1.0):
            out.append(passed("AMOUNT_IN_WORDS", STAGE, "Amount in words agrees",
                              f"'{aiw['text'].strip()}' = {fmt_inr(aiw['value'])}, matching the figure."))
        else:
            out.append(hold("AMOUNT_IN_WORDS", STAGE, "Amount in words agrees",
                            f"Figure says {fmt_inr(total)} but the amount in words says {fmt_inr(aiw['value'])} "
                            f"('{aiw['text'].strip()}') — possible alteration of the invoice.", "ap"))

    # 5. Vendor GSTIN validity (format + checksum)
    gstin = inv.get("vendor_gstin")
    if gstin:
        ok, why = validate_gstin(gstin)
        out.append(passed("GSTIN_VALID", STAGE, "Vendor GSTIN valid", f"{gstin}: {why}.") if ok else
                   hold("GSTIN_VALID", STAGE, "Vendor GSTIN valid", f"{gstin}: {why}. Input tax credit is at risk.", "tax"))
    else:
        out.append(hold("GSTIN_VALID", STAGE, "Vendor GSTIN valid",
                        "No vendor GSTIN on the invoice — GST input credit cannot be claimed.", "tax"))

    # 6. Place of supply → correct tax type (CGST+SGST intra-state vs IGST inter-state)
    taxes = {t["type"] for t in inv.get("tax_lines") or []}
    if gstin and taxes:
        intra = gstin[:2] == BUYER["state_code"]
        vstate = STATE_CODES.get(gstin[:2], gstin[:2])
        expected = "CGST + SGST" if intra else "IGST"
        ok = ({"CGST", "SGST"} <= taxes and "IGST" not in taxes) if intra else (taxes == {"IGST"})
        if ok:
            out.append(passed("TAX_TYPE", STAGE, "Correct GST type",
                              f"Vendor in {vstate}, buyer in Karnataka → {expected} expected, and charged."))
        else:
            out.append(hold("TAX_TYPE", STAGE, "Correct GST type",
                            f"Vendor in {vstate}, buyer in Karnataka → {expected} expected, but invoice charges "
                            f"{' + '.join(sorted(taxes))}. Wrong tax type means no input credit; needs a corrected invoice.",
                            "tax"))
    else:
        out.append(skipped("TAX_TYPE", STAGE, "Correct GST type", "No itemised GST components to verify."))

    # 7. Effective GST rate is a real slab
    base = sub if sub is not None else (line_sum if not inv.get("prices_include_tax") else None)
    if tax and base:
        rate = tax / base * 100
        slab = min(GST_SLABS, key=lambda s: abs(s - rate))
        if abs(slab - rate) <= 0.3:
            out.append(passed("TAX_RATE", STAGE, "GST rate plausible", f"Effective GST {rate:.2f}% ≈ {slab}% slab.",
                              effective_rate=round(rate, 2)))
        else:
            out.append(note("TAX_RATE", STAGE, "GST rate plausible",
                            f"Effective GST {rate:.2f}% is not a standard slab — mixed-rate invoice or calculation error.",
                            effective_rate=round(rate, 2)))

    # 8. Billed to us?
    bg = inv.get("buyer_gstin")
    if bg and bg != BUYER["gstin"]:
        out.append(hold("BILLED_TO_US", STAGE, "Addressed to our entity",
                        f"Invoice is addressed to GSTIN {bg}, not ours ({BUYER['gstin']}).", "ap"))
    elif bg:
        out.append(passed("BILLED_TO_US", STAGE, "Addressed to our entity", f"Billed to {BUYER['name']} ({bg})."))
    else:
        out.append(note("BILLED_TO_US", STAGE, "Addressed to our entity",
                        "Our GSTIN is not printed on the invoice — input credit may need the vendor to re-issue."))

    # 9. Dates
    d = inv.get("invoice_date")
    if d:
        age = days_between(d, today.isoformat())
        if age is not None and age < 0:
            out.append(hold("INVOICE_DATE", STAGE, "Invoice date sensible",
                            f"Invoice is dated {d}, {-age} day(s) in the future.", "ap"))
        elif age is not None and age > policy["stale_invoice_days"]:
            out.append(hold("INVOICE_DATE", STAGE, "Invoice date sensible",
                            f"Invoice is {age} days old (limit {policy['stale_invoice_days']}) — stale or re-submitted.", "ap"))
        else:
            out.append(passed("INVOICE_DATE", STAGE, "Invoice date sensible", f"Dated {d} ({age} days ago)."))
    if inv.get("currency", "INR") != "INR":
        out.append(hold("CURRENCY", STAGE, "Currency", f"Invoice is in {inv['currency']}; needs FX booking.", "ap"))
    return out
