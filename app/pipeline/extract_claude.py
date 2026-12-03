"""Claude-based extraction (used when an Anthropic credential is configured).

Design choices:
  * The original file goes to Claude natively (PDF document block / image block),
    so scans, rotated pages and odd layouts are read by a vision-capable model.
  * Output is constrained by a JSON schema (structured outputs) — no regex-parsing
    of free text, no malformed JSON.
  * The model only *reads*; it is told never to compute or guess. All arithmetic,
    matching and the final decision stay in deterministic code.
  * Every value is grounded afterwards against the locally-read text; a value
    that cannot be found on the page is down-weighted and flagged.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re

from ..config import CLAUDE_MODEL
from ..util import normalize_invoice_number

log = logging.getLogger("ledgerly.claude")

_NULLABLE_STR = {"anyOf": [{"type": "string"}, {"type": "null"}]}
_NULLABLE_NUM = {"anyOf": [{"type": "number"}, {"type": "null"}]}


def _field(kind=_NULLABLE_STR):
    return {
        "type": "object",
        "properties": {"value": kind, "confidence": {"type": "number"}, "evidence": _NULLABLE_STR},
        "required": ["value", "confidence", "evidence"],
        "additionalProperties": False,
    }


FIELD_NAMES_STR = ["vendor_name", "vendor_gstin", "buyer_gstin", "invoice_number", "invoice_date", "due_date",
                   "po_reference", "service_period", "payment_terms", "bank_account", "ifsc", "bank_name", "account_name"]
FIELD_NAMES_NUM = ["subtotal", "total"]

SCHEMA = {
    "type": "object",
    "properties": {
        "fields": {
            "type": "object",
            "properties": {**{k: _field() for k in FIELD_NAMES_STR}, **{k: _field(_NULLABLE_NUM) for k in FIELD_NAMES_NUM}},
            "required": FIELD_NAMES_STR + FIELD_NAMES_NUM,
            "additionalProperties": False,
        },
        "line_items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "description": {"type": "string"}, "hsn": _NULLABLE_STR, "quantity": _NULLABLE_NUM,
                    "unit_price": _NULLABLE_NUM, "amount": _NULLABLE_NUM, "confidence": {"type": "number"},
                },
                "required": ["description", "hsn", "quantity", "unit_price", "amount", "confidence"],
                "additionalProperties": False,
            },
        },
        "tax_lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"type": {"type": "string", "enum": ["CGST", "SGST", "IGST", "UTGST", "CESS", "OTHER"]},
                               "rate": _NULLABLE_NUM, "amount": _NULLABLE_NUM},
                "required": ["type", "rate", "amount"],
                "additionalProperties": False,
            },
        },
        "prices_include_tax": {"type": "boolean"},
        "currency": {"type": "string"},
        "notices": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["fields", "line_items", "tax_lines", "prices_include_tax", "currency", "notices"],
    "additionalProperties": False,
}

SYSTEM = """You are the document-reading component of an Accounts Payable automation system for an Indian company \
(Brightline Retail Pvt. Ltd., GSTIN 29AAHCB4821K1ZG — this is the BUYER, never the vendor).

Read the vendor invoice and transcribe what is printed. Rules:
- Transcribe, do not compute. If a value is not printed, return null — never derive, guess or fill in a value.
- Dates: convert to ISO YYYY-MM-DD. Indian invoices are day-first (03/11/2026 = 3 Nov 2026).
- Amounts: plain numbers without separators or currency symbols (1,05,610.00 -> 105610.00).
- invoice_number: the vendor's invoice / bill number exactly as printed (keep slashes, dashes, leading zeros).
- po_reference: any purchase order / work order / "your order ref" reference, exactly as printed; null if none.
- line_items: one entry per billed line as printed. quantity, unit_price and amount exactly as printed.
- tax_lines: each GST component printed (CGST/SGST/IGST/UTGST) with its rate (%) and amount. If the invoice says \
prices are inclusive of GST and states the tax amounts in a note, include them.
- subtotal: the printed taxable value / sub-total before tax; null if not printed.
- total: the printed grand total / amount payable.
- prices_include_tax: true only if the invoice states rates are inclusive of GST.
- bank_*: payee bank details printed on the invoice (account number digits only).
- notices: copy verbatim any sentence about changed bank details, new accounts, or payment instructions that \
differ from normal; otherwise an empty list.
- confidence: 0-1, your certainty that the transcription is exactly right (lower it for blurry or ambiguous text).
- evidence: the short verbatim snippet the value was read from."""


def claude_configured() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


class ClaudeExtractor:
    name = "claude"

    def __init__(self, data: bytes, filename: str, local_text: str = ""):
        self.data = data
        self.filename = filename
        self.local_text = local_text

    def _content_block(self) -> dict:
        b64 = base64.standard_b64encode(self.data).decode("ascii")
        name = self.filename.lower()
        if name.endswith(".pdf"):
            return {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": b64}}
        media = "image/png" if name.endswith(".png") else "image/webp" if name.endswith(".webp") else "image/jpeg"
        return {"type": "image", "source": {"type": "base64", "media_type": media, "data": b64}}

    def extract(self) -> dict:
        import anthropic

        client = anthropic.Anthropic(timeout=120.0, max_retries=2)
        response = client.beta.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=16000,
            system=SYSTEM,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": [
                self._content_block(),
                {"type": "text", "text": "Extract this invoice into the schema."},
            ]}],
        )
        if response.stop_reason == "refusal":
            raise RuntimeError("Model declined to process the document")
        if response.stop_reason == "max_tokens":
            raise RuntimeError("Extraction output was truncated (max_tokens)")
        text = next(b.text for b in response.content if b.type == "text")
        raw = json.loads(text)
        self.usage = {"input_tokens": response.usage.input_tokens, "output_tokens": response.usage.output_tokens,
                      "model": response.model, "request_id": getattr(response, "_request_id", None)}
        return self._post_process(raw)

    def _post_process(self, raw: dict) -> dict:
        fields = {}
        haystack = re.sub(r"[\s,]", "", self.local_text.upper())
        for k, v in raw["fields"].items():
            if v is None or v.get("value") in (None, ""):
                fields[k] = None
                continue
            conf = float(v.get("confidence") or 0.8)
            source = "claude"
            if haystack and k in ("invoice_number", "po_reference", "vendor_gstin", "bank_account", "ifsc", "total"):
                if not _grounded(k, v["value"], haystack):
                    conf *= 0.6
                    source = "claude-ungrounded"
            fields[k] = {"value": v["value"], "confidence": round(min(conf, 0.99), 3), "source": source,
                         "evidence": v.get("evidence")}
        for li in raw["line_items"]:
            li["evidence"] = li.get("description")
        taxes = [t for t in raw["tax_lines"] if t.get("amount") is not None]
        return {
            "fields": fields,
            "line_items": [li for li in raw["line_items"] if li.get("amount") is not None],
            "tax_lines": taxes,
            "tax_total": round(sum(t["amount"] for t in taxes), 2) if taxes else None,
            "prices_include_tax": raw.get("prices_include_tax", False),
            "currency": raw.get("currency") or "INR",
            "notices": raw.get("notices", []),
        }


def _grounded(field: str, value, haystack: str) -> bool:
    """Does the extracted value literally appear in the page text (ignoring spacing/commas)?"""
    if field == "total":
        try:
            v = float(value)
        except (TypeError, ValueError):
            return False
        return f"{v:.2f}".replace(".00", "") in haystack or f"{v:.2f}" in haystack
    s = re.sub(r"[\s,]", "", str(value).upper())
    if s in haystack:
        return True
    if field == "invoice_number":
        return normalize_invoice_number(value) in normalize_invoice_number(haystack)
    return False
