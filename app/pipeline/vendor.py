"""Stage: Vendor — is this a real, approved vendor, and are we paying the right account?"""
from __future__ import annotations

import re

from rapidfuzz import fuzz

from ..util import mask_account, normalize_name
from .models import Check, hold, note, passed, reject

STAGE = "vendor"


def identify(inv: dict, vendors: list[dict]) -> tuple[dict | None, str, float]:
    """Return (vendor, method, confidence). GSTIN is authoritative; name is a fallback."""
    g = (inv.get("vendor_gstin") or "").upper()
    if g:
        for v in vendors:
            if v["gstin"] == g:
                return v, "gstin", 1.0
    name = normalize_name(inv.get("vendor_name"))
    if name:
        scored = sorted(((fuzz.token_set_ratio(name, normalize_name(v["legal_name"])), v) for v in vendors),
                        key=lambda t: -t[0])
        if scored and scored[0][0] >= 90:
            return scored[0][1], "name", scored[0][0] / 100
    return None, "none", 0.0


def run(inv: dict, store, vendor: dict | None, method: str, conf: float) -> list[Check]:
    out: list[Check] = []
    total = inv.get("total") or 0.0
    if vendor is None:
        out.append(reject("VENDOR_KNOWN", STAGE, "Approved vendor",
                          f"'{inv.get('vendor_name') or 'Unknown'}' (GSTIN {inv.get('vendor_gstin') or 'n/a'}) is not in the "
                          f"vendor master. Paying an un-onboarded vendor skips KYC, bank verification and sanctions checks.",
                          "vendor_mgmt", value_at_risk=total))
        return out

    how = "GSTIN match" if method == "gstin" else f"name match ({conf:.0%}) — GSTIN not usable"
    out.append(passed("VENDOR_KNOWN", STAGE, "Approved vendor",
                      f"Identified as {vendor['legal_name']} ({vendor['vendor_id']}) by {how}.",
                      vendor_id=vendor["vendor_id"], method=method))

    # Status
    if vendor["status"] != "ACTIVE":
        out.append(reject("VENDOR_ACTIVE", STAGE, "Vendor active",
                          f"{vendor['legal_name']} is {vendor['status']}: {vendor['status_reason'] or 'no reason recorded'}.",
                          "vendor_mgmt", value_at_risk=total))
    else:
        out.append(passed("VENDOR_ACTIVE", STAGE, "Vendor active", "Vendor status is ACTIVE."))

    # Identity consistency
    if method == "name" and inv.get("vendor_gstin") and inv["vendor_gstin"] != vendor["gstin"]:
        out.append(hold("VENDOR_IDENTITY", STAGE, "Identity consistent",
                        f"Name matches {vendor['legal_name']} but the GSTIN on the invoice ({inv['vendor_gstin']}) differs "
                        f"from the one on file ({vendor['gstin']}) — possible impersonation.", "fraud", value_at_risk=total))
    elif method == "gstin" and inv.get("vendor_name"):
        sim = fuzz.token_set_ratio(normalize_name(inv["vendor_name"]), normalize_name(vendor["legal_name"]))
        if sim < 70:
            out.append(note("VENDOR_IDENTITY", STAGE, "Identity consistent",
                            f"GSTIN matches {vendor['legal_name']} but the printed name '{inv['vendor_name']}' differs "
                            f"({sim:.0f}% similar) — trade name or re-branding?"))
        else:
            out.append(passed("VENDOR_IDENTITY", STAGE, "Identity consistent",
                              f"Printed name and GSTIN both match the vendor master ({sim:.0f}% name similarity)."))

    # Bank details — the classic business-email-compromise attack surface
    bank = inv.get("bank") or {}
    acct = re.sub(r"\D", "", bank.get("account_number") or "")
    ifsc = (bank.get("ifsc") or "").upper()
    notices = inv.get("notices") or []
    on_file = re.sub(r"\D", "", vendor["bank_account"] or "")
    if acct and acct != on_file:
        out.append(hold("BANK_MATCH", STAGE, "Bank account matches master",
                        f"Invoice asks for payment to a/c {mask_account(acct)} ({bank.get('bank_name') or ifsc or 'unknown bank'}), "
                        f"but the verified account on file is {mask_account(on_file)} ({vendor['bank_name']}). "
                        + ("The invoice also carries a 'bank details changed' notice — a textbook payment-diversion pattern. "
                           if notices else "")
                        + "Payment blocked until the change is verified by a call-back to the phone number on file "
                          f"({vendor['phone']}), never to contact details printed on the invoice.",
                        "fraud", value_at_risk=total, invoice_account=mask_account(acct), master_account=mask_account(on_file),
                        notices=notices))
    elif ifsc and vendor["ifsc"] and ifsc != vendor["ifsc"].upper():
        out.append(hold("BANK_MATCH", STAGE, "Bank account matches master",
                        f"Account number matches but IFSC {ifsc} differs from the one on file ({vendor['ifsc']}).",
                        "fraud", value_at_risk=total))
    elif notices:
        out.append(note("BANK_MATCH", STAGE, "Bank account matches master",
                        "Invoice mentions a change of bank details but the printed account matches our records. "
                        "Flagged for Vendor Management awareness."))
    elif acct:
        out.append(passed("BANK_MATCH", STAGE, "Bank account matches master",
                          f"Payee account {mask_account(acct)} matches the verified account on file."))
    else:
        out.append(passed("BANK_MATCH", STAGE, "Bank account matches master",
                          f"No bank details printed — payment will go to the verified account on file ({mask_account(on_file)})."))
    return out
