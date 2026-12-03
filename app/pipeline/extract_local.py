"""Local (offline) extraction engine: layout-aware rules over the cell grid.

Works on text PDFs and OCR output alike. It is deliberately *general* rather than
template-based: labels are matched through synonym lists, values are taken from
the same cell ("Bill No: X"), the next cell on the row ("Invoice #   X") or the
cell directly below, and line items are found by a self-verifying rule —
a row is a line item only if it contains numbers q, r, a with q x r = a.

Every field carries a confidence score and the evidence text it came from, so the
UI can show *why* the machine believes what it believes.
"""
from __future__ import annotations

import re
from itertools import combinations

from ..config import BUYER
from ..util import DATE_PATTERN, GSTIN_RE, parse_date, parse_money, validate_gstin, words_to_number
from .document import Cell, Document

NUM_CELL = re.compile(r"^(?:rs\.?|inr|₹)?\s*-?\d[\d,]*(?:\.\d+)?$", re.I)
LABELS: dict[str, list[str]] = {
    "invoice_number": [r"tax\s*invoice\s*(?:no|number|#)", r"invoice\s*(?:no|number|num|#)", r"inv\.?\s*(?:no|#)",
                       r"bill\s*(?:no|number|#)", r"document\s*(?:no|number)"],
    "invoice_date": [r"invoice\s*date", r"bill\s*date", r"date\s*of\s*(?:invoice|issue|supply)", r"dated", r"date"],
    "due_date": [r"due\s*date", r"payment\s*due(?:\s*date)?", r"pay\s*by"],
    "po_reference": [r"customer\s*po(?:\s*(?:no|number|#))?", r"p\.?\s*o\.?\s*(?:no|number|#|ref(?:erence)?)",
                     r"purchase\s*order(?:\s*(?:no|number|#|ref))?", r"your\s*(?:order|po)(?:\s*(?:ref|no|number|#))?",
                     r"order\s*(?:ref|reference)", r"work\s*order(?:\s*(?:no|#))?"],
    "service_period": [r"service\s*period", r"billing\s*period", r"period", r"for\s*the\s*month\s*of"],
    "payment_terms": [r"payment\s*terms", r"terms"],
    "bank_account": [r"(?:a/?c|account|acct)\.?\s*(?:no|number|#)"],
    "bank_name": [r"bank\s*name", r"bank"],
    "account_name": [r"account\s*name", r"a/?c\s*name", r"beneficiary(?:\s*name)?"],
}
SUBTOTAL_LABELS = [r"sub\s*-?\s*total", r"taxable\s*(?:value|amount)", r"total\s*taxable", r"amount\s*before\s*tax"]
TOTAL_LABELS = [r"grand\s*total", r"total\s*amount\s*payable", r"invoice\s*total", r"net\s*(?:amount\s*)?payable",
                r"amount\s*payable", r"total\s*amount\s*due", r"amount\s*due", r"balance\s*due", r"total\s*(?:value|amount)",
                r"total(?:\s*(?:rs\.?|inr|\(inr\)))?"]
HEADING_RE = re.compile(r"^(tax\s*)?invoice$|^bill$|original|recipient|credit\s*bill|payment\s*reminder|^tax invoice|"
                        r"bill of supply|^invoice\b|duplicate|triplicate", re.I)
BANK_CHANGE_RE = re.compile(r"(bank|account)\s+details?\s+(have|has)\s+(been\s+)?changed|change\s+(in|of)\s+bank|"
                            r"new\s+(bank\s+)?account|remit\s+[^.]*new\s+account|account\s+is\s+no\s+longer", re.I)
INCLUSIVE_RE = re.compile(r"inclusive\s+of\s+(all\s+)?(gst|taxes|tax)|incl\.?\s*(of\s*)?gst|gst\s+inclusive", re.I)
TAX_RE = re.compile(r"\b(CGST|SGST|UTGST|IGST)\b", re.I)
IFSC_RE = re.compile(r"\b([A-Z]{4}0[A-Z0-9]{6})\b")


def _label_regex(pattern: str) -> re.Pattern:
    return re.compile(r"^\s*(?:" + pattern + r")\.?\s*(?:[:#\-–]\s*)?(.*)$", re.I)


def _f(value, conf: float, source: str, evidence: str | None = None) -> dict:
    return {"value": value, "confidence": round(max(0.0, min(conf, 1.0)), 3), "source": source, "evidence": evidence}


class LocalExtractor:
    name = "local-rules"

    def __init__(self, doc: Document):
        self.doc = doc
        self.rows = doc.rows
        self.base_conf = 1.0 if not doc.ocr_used else max(0.5, min(0.97, (doc.ocr_mean_conf or 0.8)))

    # -- generic label lookup ---------------------------------------------------
    def _cell_conf(self, *cells: Cell) -> float:
        if not self.doc.ocr_used:
            return 1.0
        return min(c.conf for c in cells) if cells else self.base_conf

    def _below(self, cell: Cell) -> Cell | None:
        best = None
        for row in self.rows:
            for c in row:
                if c.page != cell.page or c.y0 <= cell.y1 - 1 or c.y0 - cell.y1 > 2.2 * max(cell.h, 6):
                    continue
                overlap = min(c.x1, cell.x1) - max(c.x0, cell.x0)
                if overlap > 0 and (best is None or c.y0 < best.y0):
                    best = c
        return best

    def find_labelled(self, field: str, validator=None, patterns=None) -> dict | None:
        for pat in patterns or LABELS[field]:
            rx = _label_regex(pat)
            for row in self.rows:
                for i, cell in enumerate(row):
                    m = rx.match(cell.text)
                    if not m:
                        continue
                    candidates: list[tuple[str, str, list[Cell]]] = []
                    rest = m.group(1).strip()
                    if rest:
                        candidates.append((rest, "same-cell", [cell]))
                    if i + 1 < len(row):
                        candidates.append((row[i + 1].text.strip(" :"), "label-right", [cell, row[i + 1]]))
                    below = self._below(cell)
                    if below is not None:
                        candidates.append((below.text.strip(" :"), "label-below", [cell, below]))
                    for value, source, cells in candidates:
                        v = validator(value) if validator else value
                        if v not in (None, ""):
                            base = {"same-cell": 0.96, "label-right": 0.95, "label-below": 0.85}[source]
                            ev = " ".join(c.text for c in cells)
                            return _f(v, base * self._cell_conf(*cells), source, ev)
        return None

    def amount_for_labels(self, patterns: list[str]) -> dict | None:
        """Find a label in a row and return the right-most money value on that row."""
        for pat in patterns:
            rx = re.compile(r"^\s*(?:" + pat + r")\b", re.I)
            for row in self.rows:
                for i, cell in enumerate(row):
                    if not rx.search(cell.text):
                        continue
                    if TAX_RE.search(cell.text) and "total" not in pat:
                        continue
                    nums = [c for c in row[i + 1:] if NUM_CELL.match(c.text.strip())]
                    if nums:
                        val = parse_money(nums[-1].text)
                        return _f(val, 0.95 * self._cell_conf(cell, nums[-1]), "label-right",
                                  f"{cell.text}  {nums[-1].text}")
                    tail = re.sub(r"^\s*(?:" + pat + r")\s*[:\-]?", "", cell.text, flags=re.I).strip()
                    if tail and NUM_CELL.match(tail):
                        return _f(parse_money(tail), 0.93 * self._cell_conf(cell), "same-cell", cell.text)
        return None

    # -- validators -------------------------------------------------------------
    @staticmethod
    def _v_invoice_number(v: str):
        v = v.strip().strip(":").strip()
        if not v or len(v) > 32 or not re.search(r"\d", v):
            return None
        if parse_date(v) or re.fullmatch(DATE_PATTERN, v):
            return None
        if re.search(r"date", v, re.I):
            return None
        return v.split()[0] if len(v.split()) > 1 and re.search(r"\d", v.split()[0]) else v

    @staticmethod
    def _v_date(v: str):
        m = re.search(DATE_PATTERN, v)
        return parse_date(m.group(0)) if m else None

    @staticmethod
    def _v_po(v: str):
        m = re.search(r"[A-Za-z]{0,4}[\-/ ]?\d{3,}[\w\-/]*", v)
        return m.group(0).strip() if m else None

    @staticmethod
    def _v_text(v: str):
        v = v.strip()
        return v if 2 <= len(v) <= 60 else None

    @staticmethod
    def _v_account(v: str):
        d = re.sub(r"[\s\-]", "", v)
        m = re.search(r"\d{9,18}", d)
        return m.group(0) if m else None

    # -- specialised extractors ---------------------------------------------------
    def vendor_name(self) -> dict | None:
        top_limit = self.doc.page_height * 0.22
        buyer = BUYER["name"].lower()
        best = None
        for row in self.rows:
            for c in row:
                if c.page != 0 or c.y0 > top_limit:
                    continue
                t = c.text.strip()
                if len(t) < 4 or HEADING_RE.search(t) or buyer in t.lower() or GSTIN_RE.search(t.upper()):
                    continue
                if sum(ch.isdigit() for ch in t) > len(t) * 0.25 or "@" in t:
                    continue
                if not re.search(r"[A-Za-z]{3,}", t):
                    continue
                if best is None or c.h > best.h + 0.5:
                    best = c
        if not best:
            return None
        return _f(best.text.strip(), 0.88 * self._cell_conf(best), "largest-heading", best.text)

    def gstins(self) -> tuple[dict | None, dict | None]:
        found: list[tuple[str, str]] = []
        for row in self.rows:
            for c in row:
                text = c.text.upper()
                for tok in re.findall(r"[0-9A-Z]{15}", re.sub(r"[\s:]", " ", text)):
                    rep = repair_gstin(tok)
                    if rep and rep not in [f[0] for f in found]:
                        found.append((rep, c.text))
        vendor = buyer = None
        for g, ev in found:
            ok, _ = validate_gstin(g)
            if g == BUYER["gstin"] or _hamming(g, BUYER["gstin"]) <= 2:
                buyer = buyer or _f(g, 0.97 if ok else 0.6, "pattern", ev)
            elif vendor is None:
                vendor = _f(g, (0.97 if ok else 0.55) * self.base_conf, "pattern", ev)
        return vendor, buyer

    def line_items(self) -> list[dict]:
        items = []
        stop = re.compile(r"sub\s*total|taxable|grand|total|cgst|sgst|igst|amount in words|rupees", re.I)
        for row in self.rows:
            texts = [c.text.strip() for c in row]
            if any(stop.search(t) for t in texts):
                continue
            nums = [(i, parse_money(t)) for i, t in enumerate(texts) if NUM_CELL.match(t)]
            if len(nums) < 3:
                continue
            best = None
            for (iq, q), (ir, r), (ia, a) in combinations(nums, 3):
                if not (iq < ir < ia) or q is None or r is None or a is None or q <= 0 or r <= 0:
                    continue
                if abs(q * r - a) <= max(1.0, 0.002 * a):
                    if best is None or ia > best[2][0]:
                        best = ((iq, q), (ir, r), (ia, a))
            if not best:
                continue
            (iq, q), (ir, r), (ia, a) = best
            desc_parts, hsn = [], None
            for i, t in enumerate(texts[:iq]):
                if re.fullmatch(r"\d{4,8}", t):
                    hsn = t
                elif re.fullmatch(r"\d{1,3}[.)]?", t):
                    continue
                elif re.search(r"[A-Za-z]", t):
                    desc_parts.append(re.sub(r"^\d{1,3}[.)]?\s+", "", t))
            if not desc_parts:
                continue
            cells = [row[iq], row[ir], row[ia]]
            items.append({
                "description": " ".join(desc_parts), "hsn": hsn, "quantity": q, "unit_price": r, "amount": a,
                "confidence": round(0.97 * self._cell_conf(*cells), 3), "evidence": "  ".join(texts),
            })
        return items

    def tax_lines(self) -> list[dict]:
        out = []
        for row in self.rows:
            for i, cell in enumerate(row):
                m = TAX_RE.search(cell.text)
                if not m or re.search(r"includes|inclusive|\+", cell.text, re.I):
                    continue
                nums = [c for c in row[i + 1:] if NUM_CELL.match(c.text.strip())]
                rate_m = re.search(r"(\d+(?:\.\d+)?)\s*%", cell.text)
                if nums:
                    out.append({"type": m.group(1).upper(), "rate": float(rate_m.group(1)) if rate_m else None,
                                "amount": parse_money(nums[-1].text), "evidence": f"{cell.text}  {nums[-1].text}"})
                break
        return out

    def inclusive_taxes(self, text: str, total: float | None, vendor_gstin: dict | None) -> list[dict]:
        """GST embedded in inclusive prices.

        1) read the stated components ("Includes CGST 9% Rs. 8,055.00 ..."), discarding implausible reads;
        2) CGST and SGST are always equal halves — if only one is legible, mirror it;
        3) if none is legible, back-calculate from the stated rate: tax = total − total / (1 + rate).
        """
        rate_m = re.search(r"inclusive\s+of\s+(?:all\s+)?(?:gst|taxes|tax)\s*@?\s*(\d+(?:\.\d+)?)\s*%", text, re.I)
        rate = float(rate_m.group(1)) if rate_m else None
        found: dict[str, dict] = {}
        for m in re.finditer(r"(CGST|SGST|IGST|UTGST)\s*(?:@?\s*(\d+(?:\.\d+)?)\s*%)?[^\d+]{0,12}?([\d,]+\.\d{2})",
                             text, re.I):
            amt = parse_money(m.group(3))
            if amt is None or (total and amt > total * 0.3):
                continue  # implausible OCR read
            found.setdefault(m.group(1).upper(), {"type": m.group(1).upper(),
                                                  "rate": float(m.group(2)) if m.group(2) else None,
                                                  "amount": amt, "evidence": m.group(0)})
        if ("CGST" in found) ^ ("SGST" in found):
            have = found.get("CGST") or found.get("SGST")
            other = "SGST" if "CGST" in found else "CGST"
            found[other] = {"type": other, "rate": have["rate"], "amount": have["amount"],
                            "evidence": f"{other} illegible — mirrored from {have['type']} (intra-state halves are equal)"}
        if not found and rate and total:
            tax = round(total - total / (1 + rate / 100), 2)
            intra = vendor_gstin and vendor_gstin["value"][:2] == BUYER["state_code"]
            if intra:
                half = round(tax / 2, 2)
                return [{"type": t, "rate": rate / 2, "amount": half,
                         "evidence": f"Back-calculated from GST-inclusive total @ {rate:g}%"} for t in ("CGST", "SGST")]
            return [{"type": "IGST", "rate": rate, "amount": tax,
                     "evidence": f"Back-calculated from GST-inclusive total @ {rate:g}%"}]
        for t in found.values():
            if t["rate"] is None and rate:
                t["rate"] = rate / 2 if t["type"] in ("CGST", "SGST", "UTGST") else rate
        return [found[k] for k in ("CGST", "SGST", "UTGST", "IGST") if k in found]

    # -- orchestration ------------------------------------------------------------
    def extract(self) -> dict:
        text = self.doc.text
        f: dict[str, dict | None] = {}
        f["vendor_name"] = self.vendor_name()
        f["vendor_gstin"], f["buyer_gstin"] = self.gstins()
        f["invoice_number"] = self.find_labelled("invoice_number", self._v_invoice_number)
        f["invoice_date"] = self.find_labelled("invoice_date", self._v_date)
        f["due_date"] = self.find_labelled("due_date", self._v_date)
        f["po_reference"] = self.find_labelled("po_reference", self._v_po)
        if not f["po_reference"]:
            m = re.search(r"\bP\.?O\.?\s*[-#:]?\s*(?:No\.?\s*)?[:\-]?\s*([A-Z]{0,3}-?\d{3,})", text)
            if m:
                f["po_reference"] = _f(m.group(1), 0.7 * self.base_conf, "pattern", m.group(0))
        f["service_period"] = self.find_labelled("service_period", self._v_text)
        f["payment_terms"] = self.find_labelled("payment_terms", self._v_text)

        items = self.line_items()
        inclusive = bool(INCLUSIVE_RE.search(text))
        taxes = self.tax_lines()
        f["total"] = self.amount_for_labels(TOTAL_LABELS)
        f["subtotal"] = self.amount_for_labels(SUBTOTAL_LABELS)
        line_sum = round(sum(i["amount"] for i in items), 2) if items else None

        # Amount in words — an independent second reading of the total
        words_row = next((" ".join(c.text for c in row) for row in self.rows
                          if re.search(r"rupees|\bonly\b", " ".join(c.text for c in row), re.I)
                          and re.search(r"thousand|lakh|hundred|crore", " ".join(c.text for c in row), re.I)), None)
        words_total = words_to_number(words_row) if words_row else None
        amount_in_words = {"text": words_row, "value": words_total} if words_row else None

        if inclusive and not taxes:
            taxes = self.inclusive_taxes(text, f["total"]["value"] if f["total"] else (line_sum or words_total),
                                         f.get("vendor_gstin"))
        tax_total = round(sum(t["amount"] or 0 for t in taxes), 2) if taxes else None

        if f["total"] is not None and words_total is not None and abs(words_total - f["total"]["value"]) <= 1:
            f["total"]["confidence"] = max(f["total"]["confidence"], 0.95)
            f["total"]["evidence"] += f"  ·  confirmed by amount in words ({words_total:,.2f})"
        if f["total"] is None and line_sum is not None:
            derived = round(line_sum + (tax_total or 0) if not inclusive else line_sum, 2)
            if words_total is not None and abs(words_total - derived) <= 1:
                f["total"] = _f(derived, 0.93, "derived+words",
                                f"Total figure unreadable. Line items give {derived:,.2f}; the amount in words "
                                f"('{words_row.strip()}') independently gives {words_total:,.2f} — two sources agree.")
            else:
                f["total"] = _f(derived, 0.6, "derived", "No readable total — derived from line items + tax")
        elif f["total"] is None and words_total is not None:
            f["total"] = _f(words_total, 0.75, "words", f"Total read from amount in words: '{words_row}'")
        if f["subtotal"] is None:
            if inclusive and f["total"] and f["total"]["value"] is not None:
                if tax_total is not None:
                    f["subtotal"] = _f(round(f["total"]["value"] - tax_total, 2), 0.85, "derived",
                                       "Prices are GST-inclusive: taxable value = total − GST")
            elif line_sum is not None:
                f["subtotal"] = _f(line_sum, 0.8, "derived", "Sum of line items")

        f["bank_account"] = self.find_labelled("bank_account", self._v_account)
        ifsc = IFSC_RE.search(text.upper())
        f["ifsc"] = _f(ifsc.group(1), 0.95 * self.base_conf, "pattern", ifsc.group(0)) if ifsc else None
        f["bank_name"] = self.find_labelled("bank_name", lambda v: v.strip() if re.search(r"[A-Za-z]{3,}", v) and len(v) < 60 else None)
        f["account_name"] = self.find_labelled("account_name", self._v_text)

        notices = [" ".join(c.text for c in row) for row in self.rows if BANK_CHANGE_RE.search(" ".join(c.text for c in row))]
        currency = "USD" if re.search(r"\bUSD\b|\$\s?\d", text) else "INR"

        return {
            "fields": f,
            "line_items": items,
            "tax_lines": taxes,
            "tax_total": tax_total,
            "prices_include_tax": inclusive,
            "currency": currency,
            "notices": notices,
            "amount_in_words": amount_in_words,
        }


# ----------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------
_TO_DIGIT = {"O": "0", "D": "0", "Q": "0", "I": "1", "L": "1", "Z": "2", "S": "5", "B": "8", "G": "6", "T": "7"}
_TO_ALPHA = {"0": "O", "1": "I", "2": "Z", "5": "S", "8": "B", "6": "G", "7": "T", "4": "A"}
_AMBIGUOUS = {"O": "0", "0": "O", "I": "1", "1": "I", "L": "1", "S": "5", "5": "S", "B": "8", "8": "B",
              "Z": "2", "2": "Z", "G": "6", "6": "G"}


def repair_gstin(tok: str) -> str | None:
    """Checksum-guided OCR repair for GSTINs.

    Structure is fixed: 2 digits (state) + 5 letters + 4 digits + letter (PAN) + entity char + 'Z' + check char.
    Letters/digits are first coerced by position; the two free alphanumeric positions (entity, check) are then
    disambiguated by trying the OCR-confusable alternatives and keeping the variant whose checksum is valid.
    """
    from itertools import product

    from ..util import gstin_checksum_char

    tok = tok.upper()
    if len(tok) != 15:
        return None
    pattern = "DDAAAAADDDDAXZX"
    out = []
    for ch, kind in zip(tok, pattern):
        if kind == "D":
            ch = _TO_DIGIT.get(ch, ch)
            if not ch.isdigit():
                return None
        elif kind == "A":
            ch = _TO_ALPHA.get(ch, ch)
            if not ch.isalpha():
                return None
        elif kind == "Z":
            ch = "Z" if ch in "Z2" else ch
            if ch != "Z":
                return None
        out.append(ch)
    base = "".join(out)
    if gstin_checksum_char(base[:14]) == base[14]:
        return base
    options = [(c, _AMBIGUOUS[c]) if c in _AMBIGUOUS else (c,) for c in (base[12], base[14])]
    for e, k in product(*options):
        cand = base[:12] + e + "Z" + k
        if e != "0" and gstin_checksum_char(cand[:14]) == cand[14]:
            return cand
    return base


def _hamming(a: str, b: str) -> int:
    if len(a) != len(b):
        return 99
    return sum(x != y for x, y in zip(a, b))


def to_invoice(raw: dict) -> dict:
    """Flatten an extraction result into the canonical invoice dict used downstream."""
    f = raw["fields"]

    def val(k):
        return f[k]["value"] if f.get(k) else None

    return {
        "vendor_name": val("vendor_name"),
        "vendor_gstin": val("vendor_gstin"),
        "buyer_gstin": val("buyer_gstin"),
        "invoice_number": val("invoice_number"),
        "invoice_date": val("invoice_date"),
        "due_date": val("due_date"),
        "po_reference": val("po_reference"),
        "service_period": val("service_period"),
        "payment_terms": val("payment_terms"),
        "currency": raw.get("currency", "INR"),
        "line_items": raw.get("line_items", []),
        "tax_lines": raw.get("tax_lines", []),
        "subtotal": val("subtotal"),
        "tax_total": raw.get("tax_total"),
        "total": val("total"),
        "prices_include_tax": raw.get("prices_include_tax", False),
        "bank": {"account_number": val("bank_account"), "ifsc": val("ifsc"), "bank_name": val("bank_name"),
                 "account_name": val("account_name")},
        "notices": raw.get("notices", []),
        "amount_in_words": raw.get("amount_in_words"),
    }
