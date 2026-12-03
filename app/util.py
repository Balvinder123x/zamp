"""Small, dependency-free helpers shared across the pipeline.

Everything here is deterministic and unit-tested: money parsing, date parsing,
invoice-number normalisation and GSTIN validation (including the checksum).
"""
from __future__ import annotations

import re
from datetime import date, datetime

# ----------------------------------------------------------------------------
# Money
# ----------------------------------------------------------------------------
_MONEY_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def parse_money(value) -> float | None:
    """Parse Indian / international money strings.

    "₹ 1,23,456.78" -> 123456.78, "Rs.1,234" -> 1234.0, "INR 99.5" -> 99.5
    Returns None if nothing numeric is present.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 2)
    s = str(value).replace("₹", " ")
    m = _MONEY_RE.search(s.replace(" ", ""))
    if not m:
        return None
    try:
        return round(float(m.group(0).replace(",", "")), 2)
    except ValueError:
        return None


def money_close(a: float | None, b: float | None, abs_tol: float = 1.0, rel_tol: float = 0.0) -> bool:
    if a is None or b is None:
        return False
    return abs(a - b) <= max(abs_tol, rel_tol * max(abs(a), abs(b)))


def fmt_inr(x: float | None) -> str:
    """Format a number with Indian digit grouping: 1234567.5 -> ₹12,34,567.50"""
    if x is None:
        return "—"
    neg = x < 0
    x = abs(round(x, 2))
    whole, frac = f"{x:.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return f"{'-' if neg else ''}₹{whole}.{frac}"


# ----------------------------------------------------------------------------
# Dates
# ----------------------------------------------------------------------------
_DATE_FORMATS = [
    "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%d-%m-%y",
    "%d-%b-%Y", "%d %b %Y", "%d-%B-%Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y",
    "%d %b, %Y", "%d %B, %Y", "%d-%b-%y",
]

DATE_PATTERN = (
    r"(\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}"
    r"|\d{1,2}[\s\-][A-Za-z]{3,9},?[\s\-]\d{2,4}"
    r"|[A-Za-z]{3,9}\s\d{1,2},\s?\d{4})"
)


def parse_date(value) -> str | None:
    """Return ISO date string (YYYY-MM-DD) or None. Assumes day-first (Indian convention)."""
    if not value:
        return None
    if isinstance(value, (date, datetime)):
        return value.strftime("%Y-%m-%d")
    s = re.sub(r"\s+", " ", str(value).strip().rstrip(".,"))
    s = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", s)
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def days_between(a: str | None, b: str | None) -> int | None:
    if not a or not b:
        return None
    return (datetime.strptime(b, "%Y-%m-%d") - datetime.strptime(a, "%Y-%m-%d")).days


# ----------------------------------------------------------------------------
# Invoice numbers
# ----------------------------------------------------------------------------
def normalize_invoice_number(value: str | None) -> str:
    """Canonical form used for duplicate detection.

    Vendors (and OCR) reformat the same number: "GLF/2026/0457", "GLF-2026-457",
    "glf 2026 00457" all normalise to "GLF2026457". We upper-case, split into
    alphanumeric groups and strip leading zeros from purely numeric groups.
    """
    if not value:
        return ""
    groups = re.findall(r"[A-Za-z]+|\d+", str(value).upper())
    out = []
    for g in groups:
        out.append(str(int(g)) if g.isdigit() else g)
    return "".join(out)


def normalize_name(value: str | None) -> str:
    """Normalise company names for fuzzy matching (drop legal suffixes & punctuation)."""
    if not value:
        return ""
    s = value.lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    stop = {"pvt", "private", "ltd", "limited", "llp", "inc", "co", "company", "the", "m", "s"}
    return " ".join(t for t in s.split() if t not in stop)


# ----------------------------------------------------------------------------
# GSTIN (Indian GST registration number)
# ----------------------------------------------------------------------------
GSTIN_RE = re.compile(r"\b(\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z])\b")
_GST_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

STATE_CODES = {
    "01": "Jammu & Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh",
    "05": "Uttarakhand", "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh",
    "10": "Bihar", "19": "West Bengal", "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh",
    "23": "Madhya Pradesh", "24": "Gujarat", "27": "Maharashtra", "29": "Karnataka", "30": "Goa",
    "32": "Kerala", "33": "Tamil Nadu", "36": "Telangana", "37": "Andhra Pradesh",
}


def gstin_checksum_char(first14: str) -> str:
    """Compute the GSTIN check character (mod-36 Luhn variant)."""
    total = 0
    for i, ch in enumerate(first14.upper()):
        v = _GST_CHARS.index(ch)
        p = v * (2 if i % 2 else 1)
        total += p // 36 + p % 36
    return _GST_CHARS[(36 - total % 36) % 36]


def validate_gstin(gstin: str | None) -> tuple[bool, str]:
    """Return (is_valid, reason)."""
    if not gstin:
        return False, "GSTIN missing"
    g = gstin.strip().upper()
    if len(g) != 15:
        return False, f"GSTIN must be 15 characters (got {len(g)})"
    if not re.fullmatch(r"\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]", g):
        return False, "GSTIN does not follow the state+PAN+entity+Z+check structure"
    if g[:2] not in STATE_CODES:
        return False, f"Unknown GST state code {g[:2]}"
    if gstin_checksum_char(g[:14]) != g[14]:
        return False, "GSTIN checksum digit is invalid (likely a typo or fabricated number)"
    return True, f"Valid GSTIN — {STATE_CODES[g[:2]]}"


def make_gstin(state: str, pan: str, entity: str = "1") -> str:
    base = f"{state}{pan}{entity}Z"
    return base + gstin_checksum_char(base)


_WORD_VALUES = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_WORD_SCALES = {"hundred": 100, "thousand": 1_000, "lakh": 100_000, "lakhs": 100_000, "lac": 100_000,
                "crore": 10_000_000, "crores": 10_000_000, "million": 1_000_000}


def words_to_number(text: str | None) -> float | None:
    """Parse an amount-in-words line ("Rupees One Lakh Five Thousand Six Hundred Ten Only").

    Tolerant to OCR noise: accents are stripped and each token is fuzzy-matched to the
    number vocabulary. Supports the Indian system (lakh/crore) and "... and Fifty Paise".
    Returns None when the text holds no number phrase.
    """
    if not text:
        return None
    import unicodedata

    from rapidfuzz import process

    s = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z\s-]", " ", s).replace("-", " ")
    vocab = list(_WORD_VALUES) + list(_WORD_SCALES) + ["and", "paise"]
    toks = []
    for tok in s.split():
        if len(tok) < 3:
            continue
        m = process.extractOne(tok, vocab, score_cutoff=85)
        if m:
            toks.append(m[0])

    def parse(ts: list[str]) -> int | None:
        total = current = 0
        seen = False
        for w in ts:
            if w in _WORD_VALUES:
                current += _WORD_VALUES[w]
                seen = True
            elif w == "hundred":
                current = max(current, 1) * 100
            elif w in _WORD_SCALES:
                total += max(current, 1) * _WORD_SCALES[w]
                current = 0
                seen = True
        return total + current if seen else None

    if "paise" in toks:
        pi = toks.index("paise")
        ands = [i for i, t in enumerate(toks[:pi]) if t == "and"]
        if ands:
            r, p = parse(toks[:ands[-1]]), parse(toks[ands[-1] + 1:pi])
            if r is not None:
                return round(r + (p or 0) / 100, 2)
    v = parse([t for t in toks if t not in ("and", "paise")])
    return float(v) if v is not None else None


def mask_account(acct: str | None) -> str:
    if not acct:
        return "—"
    a = re.sub(r"\s", "", acct)
    return "XXXX" + a[-4:] if len(a) > 4 else a
