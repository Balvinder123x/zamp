"""Paths, company profile and default AP policy.

Policy values are *defaults*; the live values live in the `settings` table and are
editable from the UI (Policy page), so an AP lead can tighten a tolerance and
re-run an invoice to see the decision change.
"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
SEED_DIR = DATA_DIR / "seed"
SAMPLES_DIR = DATA_DIR / "samples"
RUNTIME_DIR = Path(os.environ.get("LEDGERLY_RUNTIME_DIR", DATA_DIR / "runtime"))
STATIC_DIR = BASE_DIR / "static"

# The company whose AP team uses the tool (all test data is fictional).
BUYER = {
    "name": "Brightline Retail Pvt. Ltd.",
    "gstin": "29AAHCB4821K1ZG",
    "state_code": "29",
    "address": "4th Floor, Prestige Tech Park, Outer Ring Road, Bengaluru 560103",
}

# Each policy entry: key -> (default, type, label, help)
POLICY_SPEC: dict[str, tuple] = {
    "price_tolerance_pct": (2.0, float, "Unit-price tolerance (%)",
                            "Max % an invoiced unit price may exceed the PO price before the invoice is held for procurement."),
    "amount_tolerance_pct": (2.0, float, "PO value tolerance (%)",
                             "Cumulative billing may exceed the PO value by at most this % (covers rounding/freight)."),
    "qty_tolerance_pct": (0.0, float, "Quantity tolerance (%)",
                          "Cumulative billed quantity may exceed ordered / received quantity by at most this %."),
    "auto_approve_limit": (1_000_000.0, float, "Auto-approval limit (₹)",
                           "Invoices above this total always need a finance controller sign-off, even if everything matches."),
    "duplicate_window_days": (120, int, "Duplicate look-back (days)",
                              "How far back to look for fuzzy duplicates (same vendor + amount, reformatted number)."),
    "inference_min_confidence": (0.80, float, "PO inference threshold",
                                 "Minimum confidence to accept a PO inferred from vendor + line items when the invoice has no PO number."),
    "extraction_min_confidence": (0.70, float, "Extraction confidence floor",
                                  "Critical fields read below this confidence are sent for human verification."),
    "stale_invoice_days": (180, int, "Stale invoice age (days)",
                           "Invoices older than this are held (GST input credit window / likely re-submission)."),
    "require_goods_receipt": (True, bool, "Enforce 3-way match",
                              "Billed quantity must not exceed quantity received (GRN) before payment."),
    "ai_engine": ("auto", str, "Extraction engine",
                  "auto = Claude when an API key is configured, else the local engine. 'local' forces the offline engine."),
    "demo_pacing_ms": (450, int, "Live-view pacing (ms)",
                       "Minimum visible time per stage so the live run view is readable during a demo. 0 = full speed."),
}

CLAUDE_MODEL = os.environ.get("LEDGERLY_CLAUDE_MODEL", "claude-opus-5-5")


def ensure_dirs() -> None:
    for d in (RUNTIME_DIR, RUNTIME_DIR / "uploads", RUNTIME_DIR / "inbox",
              RUNTIME_DIR / "outbox", RUNTIME_DIR / "exports"):
        d.mkdir(parents=True, exist_ok=True)
