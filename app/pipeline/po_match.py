"""Stage: PO match — two-way (invoice vs PO) and three-way (vs goods receipt) matching.

Handles the hard parts of matching:
  * explicit PO ("PO-4501"), implied PO ("Your Order Ref: 4506"), or no PO at all
    (inferred from the vendor's open POs by line-item similarity + price fit),
  * split billing — quantities and value already billed on earlier invoices are
    subtracted before checking this one (a PO split across invoices is normal;
    billing more than was ordered is not),
  * GST-inclusive rates — compared to the PO on an ex-tax basis,
  * price tolerance and quantity tolerance from the live policy.
"""
from __future__ import annotations

import re

from rapidfuzz import fuzz

from ..util import fmt_inr
from .models import Check, hold, note, passed, skipped

STAGE = "po_match"


# ----------------------------------------------------------------------------
# PO resolution
# ----------------------------------------------------------------------------
def resolve_reference(ref: str | None, store) -> dict | None:
    if not ref:
        return None
    po = store.po(ref.strip().upper())
    if po:
        return po
    digits = re.findall(r"\d{3,}", ref)
    for d in digits:
        row = store.one("SELECT po_number FROM purchase_orders WHERE po_number LIKE ?", (f"%{d}",))
        if row:
            return store.po(row["po_number"])
    return None


def _ex_tax_price(li: dict, inv: dict, gst_rate: float) -> float | None:
    p = li.get("unit_price")
    if p is None:
        return None
    return round(p / (1 + gst_rate / 100), 2) if inv.get("prices_include_tax") else p


def match_lines(inv: dict, po: dict) -> list[dict]:
    """Greedy one-to-one assignment of invoice lines to PO lines by description + price similarity."""
    pairs = []
    for i, li in enumerate(inv.get("line_items") or []):
        for pl in po["lines"]:
            desc = fuzz.token_set_ratio(li["description"].lower(), pl["description"].lower()) / 100
            price = _ex_tax_price(li, inv, pl["gst_rate"])
            price_sim = 0.0
            if price and pl["unit_price"]:
                price_sim = max(0.0, 1 - abs(price - pl["unit_price"]) / pl["unit_price"] * 4)
            hsn_bonus = 0.05 if li.get("hsn") and str(li["hsn"]) == str(pl["hsn"]) else 0.0
            pairs.append((0.7 * desc + 0.3 * price_sim + hsn_bonus, i, pl["line_no"], desc, price_sim))
    pairs.sort(key=lambda t: -t[0])
    used_i, used_p, out = set(), set(), {}
    for score, i, ln, desc, ps in pairs:
        if i in used_i or ln in used_p or score < 0.55:
            continue
        used_i.add(i)
        used_p.add(ln)
        out[i] = {"po_line_no": ln, "score": round(score, 3), "desc_sim": round(desc, 3), "price_sim": round(ps, 3)}
    result = []
    for i, li in enumerate(inv.get("line_items") or []):
        result.append({"invoice_line": i, "description": li["description"], **(out.get(i) or {"po_line_no": None, "score": 0})})
    return result


def infer_po(inv: dict, candidates: list[dict]) -> tuple[dict | None, list[dict]]:
    """Score each open PO of the vendor; return (best, scored list)."""
    scored = []
    inv_lines = inv.get("line_items") or []
    for po in candidates:
        m = match_lines(inv, po)
        matched = [x for x in m if x["po_line_no"]]
        coverage = len(matched) / len(inv_lines) if inv_lines else 0
        avg = min(1.0, sum(x["score"] for x in matched) / len(matched)) if matched else 0
        # value fit: invoice taxable value vs PO value (an invoice is usually <= PO)
        sub = inv.get("subtotal") or 0
        fit = 0.0
        if po["value"] and sub:
            ratio = sub / po["value"]
            fit = 1.0 if 0.05 <= ratio <= 1.02 else max(0.0, 1 - abs(ratio - 1))
        conf = round(min(0.99, 0.55 * coverage * avg + 0.25 * coverage + 0.20 * fit), 3)
        scored.append({"po_number": po["po_number"], "confidence": conf, "coverage": round(coverage, 2),
                       "line_score": round(avg, 3), "value_fit": round(fit, 2), "description": po["description"]})
    scored.sort(key=lambda s: -s["confidence"])
    best = next((p for p in candidates if scored and p["po_number"] == scored[0]["po_number"]), None)
    return best, scored


# ----------------------------------------------------------------------------
# Stage
# ----------------------------------------------------------------------------
def run(inv: dict, store, vendor: dict | None, policy: dict) -> tuple[list[Check], dict]:
    """Returns (checks, context) where context carries the matched PO + line allocations for posting."""
    out: list[Check] = []
    ctx: dict = {"po": None, "allocations": [], "method": None, "candidates": []}
    ref = inv.get("po_reference")
    total = inv.get("total") or 0.0

    po = resolve_reference(ref, store)
    if ref and po:
        method = "explicit" if po["po_number"].upper() == ref.strip().upper() else "implied"
        msg = (f"Invoice quotes {po['po_number']}." if method == "explicit"
               else f"Invoice quotes '{ref}', resolved to {po['po_number']}.")
        out.append(passed("PO_FOUND", STAGE, "Purchase order identified", msg + f" ({po['description']})",
                          po_number=po["po_number"], method=method))
    elif ref and not po:
        out.append(hold("PO_FOUND", STAGE, "Purchase order identified",
                        f"Invoice quotes PO '{ref}' but no such PO exists in the procurement system.", "procurement"))
        return out, ctx
    else:
        if vendor is None:
            out.append(skipped("PO_FOUND", STAGE, "Purchase order identified", "No PO quoted and vendor unknown."))
            return out, ctx
        candidates = store.pos_for_vendor(vendor["vendor_id"])
        best, scored = infer_po(inv, candidates)
        ctx["candidates"] = scored
        thr = policy["inference_min_confidence"]
        runner_up = scored[1]["confidence"] if len(scored) > 1 else 0.0
        if best and scored[0]["confidence"] >= thr and scored[0]["confidence"] - runner_up >= 0.15:
            po, method = best, "inferred"
            out.append(note("PO_FOUND", STAGE, "Purchase order identified",
                            f"No PO number on the invoice. Inferred {po['po_number']} ({po['description']}) with "
                            f"{scored[0]['confidence']:.0%} confidence from {len(candidates)} open PO(s) of this vendor — "
                            f"{scored[0]['coverage']:.0%} of lines matched"
                            + (f"; next best {scored[1]['po_number']} at {runner_up:.0%}." if len(scored) > 1 else "."),
                            po_number=po["po_number"], method=method, candidates=scored))
        else:
            why = ("vendor has no open POs" if not scored else
                   f"best candidate {scored[0]['po_number']} only {scored[0]['confidence']:.0%} (needs {thr:.0%} and a clear lead)")
            out.append(hold("PO_FOUND", STAGE, "Purchase order identified",
                            f"No PO number on the invoice and none could be inferred safely — {why}. "
                            f"Needs the requester to confirm the PO or approve as a non-PO spend.", "procurement",
                            candidates=scored))
            return out, ctx

    ctx["po"] = po
    ctx["method"] = method

    # PO ownership & status
    if vendor and po["vendor_id"] != vendor["vendor_id"]:
        out.append(hold("PO_VENDOR", STAGE, "PO belongs to this vendor",
                        f"{po['po_number']} was raised on vendor {po['vendor_id']}, not {vendor['vendor_id']}.",
                        "procurement", value_at_risk=total))
        return out, ctx
    if po["status"] != "OPEN":
        out.append(hold("PO_OPEN", STAGE, "PO open", f"{po['po_number']} is {po['status']}.", "procurement"))

    # Line matching
    matches = match_lines(inv, po)
    unmatched = [m for m in matches if not m["po_line_no"]]
    po_lines = {l["line_no"]: l for l in po["lines"]}
    if unmatched:
        out.append(hold("LINES_ON_PO", STAGE, "Every line is on the PO",
                        f"{len(unmatched)} invoice line(s) not found on {po['po_number']}: "
                        + "; ".join(f"'{m['description']}'" for m in unmatched) + ".", "procurement",
                        matches=matches))
    else:
        out.append(passed("LINES_ON_PO", STAGE, "Every line is on the PO",
                          f"All {len(matches)} line(s) mapped to PO lines "
                          + ", ".join(f"#{m['po_line_no']} ({m['score']:.0%})" for m in matches) + ".", matches=matches))

    consumption = store.po_consumption(po["po_number"])
    received = store.received_qty(po["po_number"])
    items = inv.get("line_items") or []
    price_tol = policy["price_tolerance_pct"]
    qty_tol = policy["qty_tolerance_pct"] / 100

    price_issues, price_notes, qty_issues, grn_issues, line_rows = [], [], [], [], []
    excess_value = 0.0
    for m in matches:
        if not m["po_line_no"]:
            continue
        li, pl = items[m["invoice_line"]], po_lines[m["po_line_no"]]
        price = _ex_tax_price(li, inv, pl["gst_rate"])
        qty = li.get("quantity") or 0
        prior = consumption.get(pl["line_no"], {})
        prior_qty = prior.get("qty") or 0
        recv = received.get(pl["line_no"], 0)
        var_pct = (price - pl["unit_price"]) / pl["unit_price"] * 100 if price is not None else 0
        row = {"po_line_no": pl["line_no"], "description": pl["description"], "po_price": pl["unit_price"],
               "inv_price": price, "variance_pct": round(var_pct, 2), "ordered": pl["qty"], "prior_billed": prior_qty,
               "this_invoice": qty, "received": recv, "prior_invoices": prior.get("invoices")}
        line_rows.append(row)
        if var_pct > price_tol + 1e-9:
            over = (price - pl["unit_price"]) * qty
            excess_value += over * (1 + pl["gst_rate"] / 100)
            price_issues.append(f"'{pl['description']}' billed at {fmt_inr(price)} vs PO {fmt_inr(pl['unit_price'])} "
                                f"(+{var_pct:.2f}%, limit {price_tol:g}%) — {fmt_inr(over)} over")
        elif var_pct > 0.005:
            price_notes.append(f"'{pl['description']}' +{var_pct:.2f}% ({fmt_inr(price)} vs {fmt_inr(pl['unit_price'])}), "
                               f"within the {price_tol:g}% tolerance")
        if prior_qty + qty > pl["qty"] * (1 + qty_tol) + 1e-9:
            over_q = prior_qty + qty - pl["qty"]
            excess_value += over_q * pl["unit_price"] * (1 + pl["gst_rate"] / 100)
            qty_issues.append(f"'{pl['description']}': ordered {pl['qty']:g}, already billed {prior_qty:g}"
                              + (f" ({prior.get('invoices')})" if prior.get("invoices") else "")
                              + f", this invoice {qty:g} → {over_q:g} over the PO")
        if policy["require_goods_receipt"] and prior_qty + qty > recv * (1 + qty_tol) + 1e-9:
            grn_issues.append(f"'{pl['description']}': received {recv:g}, billed to date would be {prior_qty + qty:g}")
        ctx["allocations"].append({"po_line_no": pl["line_no"], "qty": qty, "amount": round((price or 0) * qty, 2)})

    if price_issues:
        out.append(hold("PRICE_MATCH", STAGE, "Prices within tolerance", "; ".join(price_issues) + ".", "procurement",
                        value_at_risk=round(excess_value, 2), lines=line_rows))
    elif price_notes:
        out.append(note("PRICE_MATCH", STAGE, "Prices within tolerance",
                        "Close but not exact: " + "; ".join(price_notes) + ". Accepted, variance recorded.", lines=line_rows))
    elif line_rows:
        out.append(passed("PRICE_MATCH", STAGE, "Prices within tolerance",
                          "Every unit price matches the PO" + (" (compared ex-GST)" if inv.get("prices_include_tax") else "") + ".",
                          lines=line_rows))

    if qty_issues:
        out.append(hold("QTY_MATCH", STAGE, "Quantity within PO balance (split billing)",
                        "Cumulative billing exceeds the PO: " + "; ".join(qty_issues) + ".", "procurement",
                        value_at_risk=round(excess_value, 2), lines=line_rows))
    elif line_rows:
        partial = any(r["prior_billed"] > 0 for r in line_rows)
        out.append(passed("QTY_MATCH", STAGE, "Quantity within PO balance (split billing)",
                          ("Partial invoice — earlier billing accounted for; " if partial else "")
                          + "; ".join(f"#{r['po_line_no']}: {r['prior_billed'] + r['this_invoice']:g}/{r['ordered']:g} billed"
                                      for r in line_rows) + ".", lines=line_rows))

    if policy["require_goods_receipt"] and line_rows:
        if grn_issues:
            out.append(hold("GRN_MATCH", STAGE, "Goods received (3-way match)",
                            "Billing ahead of receipt: " + "; ".join(grn_issues) + ". Pay only for what was received.",
                            "receiving", lines=line_rows))
        else:
            out.append(passed("GRN_MATCH", STAGE, "Goods received (3-way match)",
                              "Goods/services receipt covers every billed quantity."))

    # PO value (catches lump-sum / non-quantity over-billing)
    sub = inv.get("subtotal")
    if sub:
        prior_val = sum((v.get("amount") or 0) for v in consumption.values())
        limit = po["value"] * (1 + policy["amount_tolerance_pct"] / 100)
        if prior_val + sub > limit + 1:
            out.append(hold("PO_VALUE", STAGE, "Within PO value",
                            f"{po['po_number']} value {fmt_inr(po['value'])}; already billed {fmt_inr(prior_val)}; this invoice "
                            f"{fmt_inr(sub)} → {fmt_inr(prior_val + sub - po['value'])} over.", "procurement"))
        else:
            out.append(passed("PO_VALUE", STAGE, "Within PO value",
                              f"{fmt_inr(prior_val + sub)} of {fmt_inr(po['value'])} billed after this invoice "
                              f"({(prior_val + sub) / po['value']:.0%})."))
    ctx["line_rows"] = line_rows
    return out, ctx
