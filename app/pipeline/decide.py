"""Stage: Decide — turn the list of checks into one clear, explainable decision.

The decision is a pure function of the checks:
    any 'reject'  -> REJECTED     (returned / closed — no payment)
    any 'hold'    -> ON_HOLD      (routed to the owner of the highest-priority exception)
    otherwise     -> APPROVED     (posted to the ledger, payment scheduled; 'note' checks are recorded)
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from ..config import BUYER
from ..util import fmt_inr, mask_account
from .models import EFFECT_RANK, ROUTE_PRIORITY, ROUTES, Check, hold, passed

STAGE = "decide"

SHORT = {
    "NOT_AN_INVOICE": "document not recognised as an invoice",
    "REQUIRED_FIELDS": "mandatory fields missing",
    "EXTRACTION_CONFIDENCE": "low-confidence read needs verification",
    "LINE_ARITHMETIC": "line items do not add up",
    "TOTAL_ARITHMETIC": "totals do not reconcile",
    "AMOUNT_IN_WORDS": "amount in words contradicts the figure",
    "GSTIN_VALID": "vendor GSTIN invalid",
    "TAX_TYPE": "wrong GST type for place of supply",
    "BILLED_TO_US": "invoice addressed to another entity",
    "INVOICE_DATE": "invoice date out of range",
    "CURRENCY": "foreign currency",
    "DUPLICATE_FILE": "file already submitted",
    "DUPLICATE_INVOICE": "duplicate invoice",
    "VENDOR_KNOWN": "vendor not onboarded",
    "VENDOR_ACTIVE": "vendor is blocked",
    "VENDOR_IDENTITY": "vendor identity mismatch",
    "BANK_MATCH": "bank details differ from vendor master — payment blocked",
    "PO_FOUND": "no purchase order matched",
    "PO_VENDOR": "PO belongs to a different vendor",
    "PO_OPEN": "PO is closed",
    "LINES_ON_PO": "items not on the PO",
    "PRICE_MATCH": "price above PO tolerance",
    "QTY_MATCH": "cumulative billing exceeds the PO",
    "GRN_MATCH": "billed before goods were received",
    "PO_VALUE": "PO value exceeded",
    "APPROVAL_LIMIT": "above auto-approval limit",
}


def approval_limit_check(inv: dict, policy: dict) -> Check:
    limit = policy["auto_approve_limit"]
    total = inv.get("total") or 0
    if total > limit:
        return hold("APPROVAL_LIMIT", STAGE, "Within auto-approval limit",
                    f"Total {fmt_inr(total)} exceeds the {fmt_inr(limit)} auto-approval limit — Finance Controller "
                    f"sign-off required even though everything matched.", "controller")
    return passed("APPROVAL_LIMIT", STAGE, "Within auto-approval limit",
                  f"{fmt_inr(total)} is within the {fmt_inr(limit)} auto-approval limit.")


def _human_date(iso: str | None) -> str:
    if not iso:
        return "the due date"
    return datetime.strptime(iso, "%Y-%m-%d").strftime("%d %b %Y")


def _due_date(inv: dict, vendor: dict | None) -> str | None:
    if inv.get("due_date"):
        return inv["due_date"]
    if inv.get("invoice_date") and vendor:
        d = datetime.strptime(inv["invoice_date"], "%Y-%m-%d").date() + timedelta(days=vendor["payment_terms_days"])
        return d.isoformat()
    return None


def decide(checks: list[Check], inv: dict, vendor: dict | None, po_ctx: dict) -> dict:
    worst = max((c.effect for c in checks), key=lambda e: EFFECT_RANK[e], default="none")
    status = {"reject": "REJECTED", "hold": "ON_HOLD"}.get(worst, "APPROVED")
    blocking = [c for c in checks if c.effect == worst and worst in ("hold", "reject")]
    notes = [c for c in checks if c.effect == "note"]
    routes = sorted({c.route for c in blocking if c.route}, key=lambda r: ROUTE_PRIORITY.index(r))
    primary = sorted(blocking, key=lambda c: ROUTE_PRIORITY.index(c.route) if c.route in ROUTE_PRIORITY else 99)
    po = po_ctx.get("po")
    total = inv.get("total") or 0

    if status == "APPROVED":
        match = "3-way" if any(c.id == "GRN_MATCH" and c.status == "pass" for c in checks) else "2-way"
        headline = (f"Approved for payment — {match} matched to {po['po_number']}" if po else "Approved for payment")
        if notes:
            headline += f", {len(notes)} note{'s' if len(notes) > 1 else ''} recorded"
        route_to = "Auto-posted to ERP · payment run"
    elif status == "REJECTED":
        lead = primary[0]
        verb = "Returned to vendor" if lead.route == "vendor" else "Rejected"
        if any(c.id == "NOT_AN_INVOICE" for c in blocking):
            lead = next(c for c in blocking if c.id == "NOT_AN_INVOICE")
            verb = "Rejected"
        headline = f"{verb} — {SHORT.get(lead.id, lead.title.lower())}"
        route_to = ROUTES[lead.route] if lead.route else "AP Team"
    else:
        lead = primary[0]
        headline = f"On hold — {SHORT.get(lead.id, lead.title.lower())}"
        if len(blocking) > 1:
            headline += f" (+{len(blocking) - 1} more issue{'s' if len(blocking) > 2 else ''})"
        route_to = ROUTES[lead.route] if lead.route else "AP Team"

    value_protected = 0.0
    if status != "APPROVED":
        value_protected = min(total, max((c.value_at_risk for c in blocking), default=0.0)) if total else 0.0

    due = _due_date(inv, vendor)
    payment = None
    if status == "APPROVED" and vendor:
        payment = {"amount": total, "scheduled_for": due, "method": "NEFT",
                   "payee": vendor["legal_name"], "account": mask_account(vendor["bank_account"]),
                   "bank": vendor["bank_name"], "ifsc": vendor["ifsc"], "source": "verified vendor master"}

    return {
        "status": status,
        "headline": headline,
        "route_to": route_to,
        "routes": [ROUTES[r] for r in routes],
        "reasons": [{"id": c.id, "title": c.title, "message": c.message, "route": ROUTES.get(c.route) if c.route else None,
                     "effect": c.effect} for c in primary],
        "notes": [{"id": c.id, "title": c.title, "message": c.message} for c in notes],
        "next_actions": next_actions(status, primary, inv, vendor, po, due),
        "payment": payment,
        "payment_block": status != "APPROVED",
        "value_protected": round(value_protected, 2),
        "summary": summarise(status, checks, inv, vendor, po_ctx, due),
    }


def next_actions(status: str, blocking: list[Check], inv: dict, vendor: dict | None, po: dict | None,
                 due: str | None) -> list[str]:
    if status == "APPROVED":
        acts = [f"Post to ledger against {po['po_number']}" if po else "Post to ledger",
                f"Schedule NEFT of {fmt_inr(inv.get('total'))} on {_human_date(due)} to the verified account on file"]
        return acts
    acts = []
    for c in blocking:
        r = c.route
        if r == "fraud":
            phone = vendor["phone"] if vendor else "the number on file"
            acts += ["Do NOT pay and do NOT reply to the email/contact details printed on this invoice",
                     f"Call the vendor on the phone number held in the vendor master ({phone}) to verify the change",
                     "If genuine: obtain signed request on letterhead + cancelled cheque; Vendor Management updates master "
                     "under maker-checker; then re-run this invoice"]
        elif r == "duplicate":
            acts += ["Close as duplicate — no payment", "Reply to vendor with original payment reference"]
        elif r == "vendor":
            acts += ["Send the drafted email asking the vendor for a corrected tax invoice"]
        elif r == "vendor_mgmt":
            acts += (["Do not pay; notify the requester that this vendor is blocked",
                      "Vendor must resolve the compliance issue before any further payment"]
                     if c.id == "VENDOR_ACTIVE" else
                     ["Route to Vendor Management to onboard (KYC, GST, bank verification) or reject",
                      "Ask the requester who engaged this vendor without onboarding"])
        elif r == "procurement":
            owner = f"{po['requester']} ({po['department']})" if po else "the requester"
            acts += [f"PO owner {owner} to approve the variance, amend the PO, or ask the vendor for a credit note"]
        elif r == "receiving":
            acts += ["Stores to confirm receipt (GRN) for the billed quantity; release only received quantity"]
        elif r == "controller":
            acts += ["Finance Controller to review and approve (above auto-approval limit)"]
        elif r == "tax":
            acts += ["Request a corrected tax invoice so input tax credit is not lost"]
        else:
            acts += ["AP analyst to verify the flagged fields against the document and re-run"]
    seen, out = set(), []
    for a in acts:
        if a not in seen:
            seen.add(a)
            out.append(a)
    return out


def summarise(status: str, checks: list[Check], inv: dict, vendor: dict | None, po_ctx: dict, due: str | None) -> str:
    who = vendor["legal_name"] if vendor else (inv.get("vendor_name") or "an unidentified vendor")
    parts = [f"Invoice {inv.get('invoice_number') or '(no number)'} from {who} for {fmt_inr(inv.get('total'))}."]
    po = po_ctx.get("po")
    if po:
        how = {"explicit": "quoted on the invoice", "implied": "resolved from the vendor's reference",
               "inferred": "inferred from the line items (no PO number printed)"}.get(po_ctx.get("method"), "")
        parts.append(f"Matched to {po['po_number']} — {how}.")
    n_pass = sum(1 for c in checks if c.status == "pass")
    n_fail = sum(1 for c in checks if c.status == "fail")
    n_warn = sum(1 for c in checks if c.status == "warn")
    parts.append(f"{len(checks)} checks run: {n_pass} passed, {n_warn} noted, {n_fail} failed.")
    if status == "APPROVED":
        parts.append(f"Posted and scheduled for payment on {_human_date(due)} to the verified bank account on file.")
    return " ".join(parts)


# ----------------------------------------------------------------------------
# Drafted communications
# ----------------------------------------------------------------------------
def draft_communications(decision: dict, checks: list[Check], inv: dict, vendor: dict | None, po_ctx: dict) -> list[dict]:
    po = po_ctx.get("po")
    num = inv.get("invoice_number") or "(no invoice number)"
    vname = vendor["legal_name"] if vendor else (inv.get("vendor_name") or "Vendor")
    vemail = vendor["email"] if vendor else None
    sig = f"\n\nRegards,\nAccounts Payable\n{BUYER['name']}\nGSTIN {BUYER['gstin']}"
    by_id = {c.id: c for c in checks}
    out = []

    def failing(cid):
        c = by_id.get(cid)
        return c if c and c.status == "fail" else None

    if (c := failing("BANK_MATCH")):
        out.append({"audience": "internal", "to": "treasury@brightline.example.in; vendor.master@brightline.example.in",
                    "subject": f"[PAYMENT BLOCKED] Bank detail change on {vname} invoice {num}",
                    "body": f"Team,\n\nInvoice {num} from {vname} for {fmt_inr(inv.get('total'))} requests payment to a bank "
                            f"account that does not match the vendor master.\n\n{c.message}\n\nThe invoice otherwise matches "
                            f"{po['po_number'] if po else 'its PO'} exactly — which is typical of payment-diversion fraud.\n\n"
                            f"Action: verify by calling {vendor['phone'] if vendor else 'the vendor'} (number from our master, "
                            f"not from the invoice). Do not reply to the sender's email thread.{sig}"})
    if (c := failing("REQUIRED_FIELDS")) and c.effect == "reject":
        missing = ", ".join(m.replace("_", " ") for m in c.data.get("missing", []))
        out.append({"audience": "vendor", "to": vemail or "(vendor email unknown)",
                    "subject": f"Invoice returned — {missing} missing ({vname}, {fmt_inr(inv.get('total'))})",
                    "body": f"Dear {vname} team,\n\nWe received your bill for {fmt_inr(inv.get('total'))}"
                            + (f" against {po['po_number']}" if po else "") + f". We are unable to process it because the "
                            f"following mandatory detail(s) are missing: {missing}.\n\nUnder GST rules a tax invoice must carry "
                            f"a unique serial number and date of issue. Please send a corrected tax invoice to "
                            f"ap@brightline.example.in quoting {po['po_number'] if po else 'our PO number'}; it will be "
                            f"processed on receipt.{sig}"})
    if (c := failing("DUPLICATE_INVOICE")) and c.effect == "reject":
        out.append({"audience": "vendor", "to": vemail or "(vendor email unknown)",
                    "subject": f"Re: {num} — already processed",
                    "body": f"Dear {vname} team,\n\nThank you for the reminder. Our records show this invoice was already "
                            f"processed ({c.data.get('original')}). {c.message.split('Evidence:')[0].strip()}\n\nWe have not "
                            f"processed it a second time. If you believe a payment is outstanding, please share your ledger "
                            f"statement and we will reconcile.{sig}"})
    if failing("QTY_MATCH") or failing("PRICE_MATCH") or failing("PO_VALUE"):
        issues = [by_id[i].message for i in ("QTY_MATCH", "PRICE_MATCH", "PO_VALUE") if failing(i)]
        to = "procurement@brightline.example.in"
        out.append({"audience": "internal", "to": to,
                    "subject": f"Approval needed: {vname} invoice {num} exceeds {po['po_number'] if po else 'PO'}",
                    "body": (f"Hi {po['requester']},\n\n" if po else "Hi,\n\n")
                            + f"Invoice {num} from {vname} ({fmt_inr(inv.get('total'))}) is on hold:\n\n- "
                            + "\n- ".join(issues)
                            + "\n\nPlease either approve the variance / amend the PO, or confirm we should ask the vendor "
                              f"for a credit note. Payment is blocked until then.{sig}"})
    if failing("VENDOR_KNOWN"):
        out.append({"audience": "internal", "to": "vendor.master@brightline.example.in",
                    "subject": f"Un-onboarded vendor billed us: {vname}",
                    "body": f"Hi,\n\nWe received invoice {num} for {fmt_inr(inv.get('total'))} from {vname} "
                            f"(GSTIN {inv.get('vendor_gstin') or 'n/a'}), which is not in the vendor master. It has not been "
                            f"paid. Please identify the requester and either complete onboarding (KYC, GST verification, "
                            f"bank validation) or confirm rejection.{sig}"})
    if failing("PO_FOUND"):
        out.append({"audience": "vendor", "to": vemail or "(vendor email unknown)",
                    "subject": f"PO reference required for invoice {num}",
                    "body": f"Dear {vname} team,\n\nWe could not match invoice {num} ({fmt_inr(inv.get('total'))}) to a "
                            f"purchase order. Please confirm the PO number it relates to.{sig}"})
    return out


def today() -> date:
    return date.today()
