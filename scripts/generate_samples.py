"""Generate the demo invoice set (fictional vendors, realistic layouts).

Each vendor gets its own layout, labels, date format and number grouping —
mirroring the real-world mess the AP team deals with. One invoice is rendered,
then degraded (rotation, noise, blur, JPEG artefacts) into an image-only "scan".

    python scripts/generate_samples.py
"""
from __future__ import annotations

import io
import json
import random
import sys
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "samples"
W, H = A4

BUYER_BLOCK = [
    "Brightline Retail Pvt. Ltd.",
    "4th Floor, Prestige Tech Park, Outer Ring Road",
    "Bengaluru, Karnataka 560103",
    "GSTIN: 29AAHCB4821K1ZG",
]


# ----------------------------------------------------------------------------
# number formatting styles (vendors differ!)
# ----------------------------------------------------------------------------
def num(x: float, style: str = "indian") -> str:
    if style == "western":
        return f"{x:,.2f}"
    if style == "plain":
        return f"{x:.2f}"
    whole, frac = f"{x:.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        g = []
        while len(head) > 2:
            g.insert(0, head[-2:])
            head = head[:-2]
        if head:
            g.insert(0, head)
        whole = ",".join(g + [tail])
    return f"{whole}.{frac}"


def qty_s(q: float) -> str:
    return str(int(q)) if float(q).is_integer() else f"{q:g}"


def words_inr(n: float) -> str:
    ones = "Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen Seventeen Eighteen Nineteen".split()
    tens = "_ _ Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()

    def two(x):
        return ones[x] if x < 20 else tens[x // 10] + ("" if x % 10 == 0 else " " + ones[x % 10])

    def three(x):
        h, r = divmod(x, 100)
        return ((ones[h] + " Hundred" + (" " if r else "")) if h else "") + (two(r) if r else "")

    n = int(round(n))
    parts = []
    for div, name in ((10**7, "Crore"), (10**5, "Lakh"), (1000, "Thousand")):
        q, n = divmod(n, div)
        if q:
            parts.append(f"{three(q)} {name}")
    if n:
        parts.append(three(n))
    return "Rupees " + " ".join(parts) + " Only"


# ----------------------------------------------------------------------------
# Layouts
# ----------------------------------------------------------------------------
def layout_classic(c: canvas.Canvas, s: dict):
    st = s.get("num_style", "indian")
    v = s["vendor"]
    c.setFont("Helvetica-Bold", 17)
    c.drawString(40, 800, v["name"])
    c.setFont("Helvetica", 8.5)
    y = 786
    for line in v["address"] + [f"GSTIN: {v['gstin']}", f"Ph: {v['phone']}  |  {v['email']}"]:
        c.drawString(40, y, line)
        y -= 11
    c.setFont("Helvetica-Bold", 16)
    c.drawRightString(555, 800, s.get("title", "TAX INVOICE"))
    c.setFont("Helvetica", 7.5)
    c.drawRightString(555, 789, "Original for Recipient")

    # meta block (label and value in separate columns)
    y = 760
    for label, value in s["meta"]:
        c.setFont("Helvetica-Bold", 9)
        c.drawString(360, y, label)
        c.setFont("Helvetica", 9)
        c.drawString(455, y, value)
        y -= 14

    # bill to
    y = 712
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(40, y, "Bill To:")
    c.setFont("Helvetica", 9)
    for i, line in enumerate(BUYER_BLOCK):
        c.drawString(40, y - 13 - i * 11, line)

    # table
    y = 640
    c.setFillColor(colors.HexColor("#E8EAEE"))
    c.rect(38, y - 5, 519, 18, stroke=0, fill=1)
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 8.5)
    heads = [(45, "S.No", "l"), (75, "Description", "l"), (318, "HSN/SAC", "l"), (395, "Qty", "r"),
             (405, "Unit", "l"), (488, "Rate", "r"), (555, "Amount", "r")]
    for x, t, a in heads:
        (c.drawRightString if a == "r" else c.drawString)(x, y, t)
    c.setFont("Helvetica", 8.5)
    y -= 20
    for i, (desc, hsn, q, unit, rate, amt) in enumerate(s["lines"], 1):
        c.drawString(45, y, str(i))
        c.drawString(75, y, desc)
        c.drawString(318, y, hsn)
        c.drawRightString(395, y, qty_s(q))
        c.drawString(405, y, unit)
        c.drawRightString(488, y, num(rate, st))
        c.drawRightString(555, y, num(amt, st))
        y -= 18
    c.line(38, y + 8, 557, y + 8)

    y -= 10
    rows = [("Sub Total", s["subtotal"])] + s["tax"] + [("Grand Total", s["total"])]
    for label, val in rows:
        bold = label.startswith("Grand")
        c.setFont("Helvetica-Bold" if bold else "Helvetica", 9.5 if bold else 9)
        c.drawString(380, y, label)
        c.drawRightString(555, y, num(val, st))
        y -= 15
    c.setFont("Helvetica-Oblique", 8.5)
    c.drawString(40, y - 5, "Amount in words: " + words_inr(s["total"]))
    _notes_and_bank(c, s, 40, y - 35)
    c.setFont("Helvetica", 8.5)
    c.drawRightString(555, 120, f"For {v['name']}")
    c.drawRightString(555, 85, "Authorised Signatory")


def layout_modern(c: canvas.Canvas, s: dict):
    st = s.get("num_style", "western")
    v = s["vendor"]
    accent = colors.HexColor(s.get("accent", "#1F3A93"))
    c.setFillColor(accent)
    c.rect(0, H - 92, W, 92, stroke=0, fill=1)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 19)
    c.drawString(40, H - 45, v["name"])
    c.setFont("Helvetica", 8.5)
    c.drawString(40, H - 60, ", ".join(v["address"]))
    c.drawString(40, H - 72, f"GSTIN {v['gstin']}   ·   {v['email']}   ·   {v['phone']}")
    c.setFont("Helvetica-Bold", 24)
    c.drawRightString(555, H - 50, s.get("title", "INVOICE"))
    c.setFillColor(colors.black)

    # billed to (left) + meta (right)
    y = H - 125
    c.setFont("Helvetica-Bold", 8)
    c.setFillColor(colors.HexColor("#6B7280"))
    c.drawString(40, y, "BILLED TO")
    c.setFillColor(colors.black)
    c.setFont("Helvetica", 9.5)
    for i, line in enumerate(BUYER_BLOCK):
        c.drawString(40, y - 14 - i * 12, line)
    for i, (label, value) in enumerate(s["meta"]):
        yy = y - i * 15
        c.setFont("Helvetica", 9)
        c.setFillColor(colors.HexColor("#6B7280"))
        c.drawString(360, yy, label)
        c.setFillColor(colors.black)
        c.setFont("Helvetica-Bold", 9.5)
        c.drawRightString(555, yy, value)

    # table
    y = H - 225
    c.setStrokeColor(accent)
    c.setLineWidth(1.4)
    c.line(40, y - 6, 555, y - 6)
    c.setFont("Helvetica-Bold", 8.5)
    for x, t, a in [(40, "Item Description", "l"), (300, "HSN", "l"), (390, "Qty", "r"),
                    (470, "Unit Price", "r"), (555, "Amount", "r")]:
        (c.drawRightString if a == "r" else c.drawString)(x, y, t)
    c.setLineWidth(0.4)
    c.setStrokeColor(colors.HexColor("#D1D5DB"))
    c.setFont("Helvetica", 9)
    y -= 24
    for desc, hsn, q, unit, rate, amt in s["lines"]:
        c.drawString(40, y, desc)
        c.drawString(300, y, hsn)
        c.drawRightString(390, y, qty_s(q))
        c.drawRightString(470, y, num(rate, st))
        c.drawRightString(555, y, num(amt, st))
        c.line(40, y - 7, 555, y - 7)
        y -= 22
    y -= 12
    rows = [(s.get("subtotal_label", "Taxable Amount"), s["subtotal"])] + s["tax"] + \
           [(s.get("total_label", "Total Amount Payable (INR)"), s["total"])]
    for label, val in rows:
        bold = label == rows[-1][0]
        if bold:
            c.setFillColor(colors.HexColor("#F3F4F6"))
            c.rect(330, y - 6, 227, 20, stroke=0, fill=1)
            c.setFillColor(colors.black)
        c.setFont("Helvetica-Bold" if bold else "Helvetica", 10 if bold else 9)
        c.drawString(340, y, label)
        c.drawRightString(552, y, num(val, st))
        y -= 18
    _notes_and_bank(c, s, 40, y - 20)
    c.setFont("Helvetica", 7.5)
    c.setFillColor(colors.HexColor("#6B7280"))
    c.drawCentredString(W / 2, 40, "This is a computer generated invoice. Subject to Bengaluru jurisdiction.")
    c.setFillColor(colors.black)


def layout_services(c: canvas.Canvas, s: dict):
    st = s.get("num_style", "indian")
    v = s["vendor"]
    c.setFont("Helvetica-Bold", 16)
    c.drawCentredString(W / 2, 805, v["name"].upper())
    c.setFont("Helvetica", 8.5)
    c.drawCentredString(W / 2, 792, ", ".join(v["address"]))
    c.drawCentredString(W / 2, 781, f"GSTIN: {v['gstin']}  |  {v['phone']}  |  {v['email']}")
    c.line(40, 772, 555, 772)
    c.setFont("Helvetica-Bold", 13)
    c.drawCentredString(W / 2, 755, s.get("title", "TAX INVOICE"))
    if s.get("stamp"):
        c.saveState()
        c.setFillColor(colors.HexColor("#B91C1C"))
        c.setFont("Helvetica-Bold", 11)
        c.drawRightString(555, 755, s["stamp"])
        c.restoreState()

    # meta as "Label: value" pairs inside one cell, two columns
    c.setFont("Helvetica", 9.5)
    y = 730
    left = s["meta"][::2]
    right = s["meta"][1::2]
    for i, (label, value) in enumerate(left):
        c.drawString(40, y - i * 15, f"{label}: {value}")
    for i, (label, value) in enumerate(right):
        c.drawString(330, y - i * 15, f"{label}: {value}")
    y = 730 - max(len(left), len(right)) * 15 - 12
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(40, y, "Recipient:")
    c.setFont("Helvetica", 9)
    for i, line in enumerate(BUYER_BLOCK):
        c.drawString(40, y - 13 - i * 11, line)

    y -= 80
    c.rect(38, y - 6, 519, 18, stroke=1, fill=0)
    c.setFont("Helvetica-Bold", 8.5)
    for x, t, a in [(45, "Sl.", "l"), (70, "Particulars", "l"), (318, "SAC", "l"), (395, "Months", "r"),
                    (475, "Rate (Rs.)", "r"), (552, "Amount (Rs.)", "r")]:
        (c.drawRightString if a == "r" else c.drawString)(x, y, t)
    c.setFont("Helvetica", 9)
    y -= 22
    for i, (desc, hsn, q, unit, rate, amt) in enumerate(s["lines"], 1):
        c.drawString(45, y, f"{i}.")
        c.drawString(70, y, desc)
        c.drawString(318, y, hsn)
        c.drawRightString(395, y, qty_s(q))
        c.drawRightString(475, y, num(rate, st))
        c.drawRightString(552, y, num(amt, st))
        y -= 18
    c.line(38, y + 6, 557, y + 6)
    y -= 12
    for label, val in [("Taxable Value", s["subtotal"])] + s["tax"] + [("Invoice Total", s["total"])]:
        c.setFont("Helvetica-Bold" if label == "Invoice Total" else "Helvetica", 9.5)
        c.drawString(360, y, label)
        c.drawRightString(552, y, num(val, st))
        y -= 15
    c.setFont("Helvetica-Oblique", 8.5)
    c.drawString(40, y - 4, words_inr(s["total"]))
    _notes_and_bank(c, s, 40, y - 32)
    c.setFont("Helvetica", 8.5)
    c.drawRightString(555, 110, f"for {v['name']}")
    c.drawRightString(555, 80, "Partner / Authorised Signatory")


def layout_simple(c: canvas.Canvas, s: dict):
    """Small-business bill: typewriter font, boxed, header details inline."""
    st = s.get("num_style", "indian")
    v = s["vendor"]
    c.setLineWidth(1)
    c.rect(30, 60, W - 60, H - 100)
    c.setFont("Courier-Bold", 18)
    c.drawCentredString(W / 2, H - 70, v["name"].upper())
    c.setFont("Courier", 9)
    for i, line in enumerate(v["address"] + [f"GSTIN : {v['gstin']}    Mob : {v['phone']}"]):
        c.drawCentredString(W / 2, H - 86 - i * 11, line)
    yy = H - 86 - (len(v["address"]) + 1) * 11 - 6
    c.line(30, yy, W - 30, yy)
    c.setFont("Courier-Bold", 11)
    c.drawCentredString(W / 2, yy - 16, s.get("title", "TAX INVOICE / CREDIT BILL"))
    y = yy - 40
    c.setFont("Courier", 10)
    for left, right in s["meta_rows"]:
        if left:
            c.drawString(45, y, left)
        if right:
            c.drawString(340, y, right)
        y -= 15
    c.drawString(45, y - 4, "To: " + BUYER_BLOCK[0] + ", Bengaluru")
    y -= 34
    c.line(30, y + 12, W - 30, y + 12)
    c.setFont("Courier-Bold", 9.5)
    for x, t, a in [(45, "Sl", "l"), (75, "Particulars", "l"), (380, "Qty", "r"), (465, "Rate", "r"), (550, "Amount", "r")]:
        (c.drawRightString if a == "r" else c.drawString)(x, y, t)
    c.line(30, y - 6, W - 30, y - 6)
    c.setFont("Courier", 9.5)
    y -= 24
    for i, (desc, hsn, q, unit, rate, amt) in enumerate(s["lines"], 1):
        c.drawString(45, y, str(i))
        c.drawString(75, y, desc)
        c.drawRightString(380, y, qty_s(q))
        c.drawRightString(465, y, num(rate, st))
        c.drawRightString(550, y, num(amt, st))
        y -= 20
    c.line(30, y + 8, W - 30, y + 8)
    y -= 10
    for label, val in s.get("summary", []):
        c.setFont("Courier-Bold", 10.5)
        c.drawString(300, y, label)
        c.drawRightString(550, y, num(val, st))
        y -= 16
    c.setFont("Courier", 8.5)
    for line in s.get("footnotes", []):
        c.drawString(45, y - 4, line)
        y -= 12
    _notes_and_bank(c, s, 45, y - 20, font="Courier")
    c.setFont("Courier", 9)
    c.drawRightString(550, 95, f"For {v['name']}")
    c.drawRightString(550, 75, "Proprietor")


def _notes_and_bank(c, s, x, y, font="Helvetica"):
    for note in s.get("notices", []):
        c.saveState()
        c.setStrokeColor(colors.HexColor("#B91C1C"))
        c.setFillColor(colors.HexColor("#FEF2F2"))
        c.rect(x - 4, y - 30, 519, 42, stroke=1, fill=1)
        c.setFillColor(colors.HexColor("#991B1B"))
        c.setFont(font + "-Bold", 9)
        c.drawString(x + 4, y, note[0])
        c.setFont(font, 8.5)
        c.drawString(x + 4, y - 13, note[1])
        if len(note) > 2:
            c.drawString(x + 4, y - 24, note[2])
        c.restoreState()
        y -= 52
    b = s.get("bank")
    if b:
        c.setFont(font + "-Bold", 9)
        c.drawString(x, y, s.get("bank_heading", "Bank Details for Payment"))
        c.setFont(font, 8.5)
        rows = [("Bank Name", b["bank"]), ("Account Name", b["name"]), ("A/c No", b["acct"]), ("IFSC", b["ifsc"])]
        for i, (k, val) in enumerate(rows):
            c.drawString(x, y - 13 - i * 11, f"{k}: {val}")
        y -= 60
    for line in s.get("terms", []):
        c.setFont(font, 7.5)
        c.drawString(x, y, line)
        y -= 10


LAYOUTS = {"classic": layout_classic, "modern": layout_modern, "services": layout_services, "simple": layout_simple}


# ----------------------------------------------------------------------------
# Vendors (as printed on their own invoices)
# ----------------------------------------------------------------------------
V = {
    "sharma": {"name": "Sharma Office Supplies Pvt. Ltd.", "address": ["No. 14, 2nd Cross, Gandhinagar", "Bengaluru, Karnataka 560009"],
               "gstin": "29AAKCS7314M1ZQ", "phone": "+91 80 4112 7788", "email": "accounts@sharmaoffice.example.in"},
    "technova": {"name": "TechNova Systems Pvt. Ltd.", "address": ["Unit 702, Kalpataru Square, Andheri East", "Mumbai, Maharashtra 400069"],
                 "gstin": "27AADCT5582P1ZK", "phone": "+91 22 6623 4100", "email": "billing@technova.example.in"},
    "greenleaf": {"name": "GreenLeaf Facility Services LLP", "address": ["88, 5th Main, HSR Layout Sector 2", "Bengaluru 560102"],
                  "gstin": "29AAJFG2291Q1ZN", "phone": "+91 80 2556 9012", "email": "finance@greenleaf.example.in"},
    "apex": {"name": "Apex Industrial Packaging Pvt. Ltd.", "address": ["Plot 23, SIDCO Industrial Estate, Ambattur", "Chennai, Tamil Nadu 600098"],
             "gstin": "33AAGCA6640R1ZA", "phone": "+91 44 2815 3300", "email": "ar@apexpack.example.in"},
    "kaveri": {"name": "Kaveri Print & Signage", "address": ["Shop 6, Avenue Road", "Bengaluru 560002"],
               "gstin": "29BQXPK4417L1Z0", "phone": "98450 22113", "email": "kaveriprints@example.in"},
    "bluestone": {"name": "Bluestone Logistics Pvt. Ltd.", "address": ["Survey 41, Hoskote Industrial Area", "Bengaluru Rural 562114"],
                  "gstin": "29AAFCB9025H1ZJ", "phone": "+91 80 4090 6655", "email": "billing@bluestone.example.in"},
    "orion": {"name": "Orion Electricals", "address": ["22, SP Road", "Bengaluru 560002"],
              "gstin": "29AARFO3318D1Z4", "phone": "+91 80 2663 1209", "email": "orion.elec@example.in"},
    "meridian": {"name": "Meridian Catering Co.", "address": ["17, Koramangala 6th Block", "Bengaluru 560095"],
                 "gstin": "29AAHCM1176E1ZG", "phone": "+91 80 4321 0098", "email": "accounts@meridiancatering.example.in"},
    "quickfix": {"name": "QuickFix Facility Solutions Pvt. Ltd.", "address": ["45, Old Madras Road, Indiranagar", "Bengaluru 560038"],
                 "gstin": "29AAQCQ5501B1ZG", "phone": "+91 99000 11223", "email": "invoices@quickfix.example.in"},
}

BANK = {
    "sharma": {"bank": "HDFC Bank, Gandhinagar", "name": "Sharma Office Supplies Pvt Ltd", "acct": "50200012345678", "ifsc": "HDFC0001234"},
    "technova": {"bank": "ICICI Bank, Andheri East", "name": "TechNova Systems Pvt Ltd", "acct": "001405008812", "ifsc": "ICIC0000014"},
    "greenleaf": {"bank": "Axis Bank, HSR Layout", "name": "GreenLeaf Facility Services LLP", "acct": "917020045566123", "ifsc": "UTIB0000009"},
    "apex_fraud": {"bank": "Yes Bank, Velachery", "name": "Apex Industrial Packaging", "acct": "019861900004521", "ifsc": "YESB0000198"},
    "bluestone": {"bank": "Kotak Mahindra Bank", "name": "Bluestone Logistics Pvt Ltd", "acct": "7512334890", "ifsc": "KKBK0000431"},
    "orion": {"bank": "Bank of Baroda, Jayanagar", "name": "Orion Electricals", "acct": "04650200001234", "ifsc": "BARB0JAYANA"},
    "meridian": {"bank": "HDFC Bank, Koramangala", "name": "Meridian Catering Co", "acct": "50200098761234", "ifsc": "HDFC0000523"},
    "quickfix": {"bank": "IndusInd Bank", "name": "QuickFix Facility Solutions", "acct": "259812004471", "ifsc": "INDB0000310"},
}


def L(desc, hsn, q, unit, rate):
    return (desc, hsn, q, unit, rate, round(q * rate, 2))


def gst_intra(sub, rate=18):
    half = round(sub * rate / 200, 2)
    return [(f"CGST @ {rate/2:g}%", half), (f"SGST @ {rate/2:g}%", half)], round(sub + 2 * half, 2)


def gst_inter(sub, rate=18):
    t = round(sub * rate / 100, 2)
    return [(f"IGST @ {rate}%", t)], round(sub + t, 2)


def build_specs() -> list[dict]:
    specs = []

    # 1. Happy path — clean text PDF, explicit PO, exact match, 3-way complete
    lines = [L("A4 Copier Paper 80 GSM (500 sheets/ream)", "4802", 200, "Ream", 245.00),
             L("Ballpoint Pens Blue (Box of 50)", "9608", 50, "Box", 180.00),
             L("Heavy Duty Stapler 24/6", "8472", 20, "Nos", 450.00)]
    sub = sum(l[5] for l in lines)
    tax, total = gst_intra(sub)
    specs.append(dict(file="01_sharma_SOS-2026-1142.pdf", layout="classic", vendor=V["sharma"], lines=lines,
                      meta=[("Invoice No.", "SOS/2026/1142"), ("Invoice Date", "25/11/2026"),
                            ("PO No.", "PO-4501"), ("Due Date", "25/12/2026")],
                      subtotal=sub, tax=tax, total=total, bank=BANK["sharma"],
                      terms=["Goods once sold will not be taken back. Interest @18% p.a. on overdue bills."]))

    # 2. Split PO — legitimate final partial invoice (completes PO-4502)
    lines = [L("Dell Latitude 5450 Laptop (i5, 16GB, 512GB SSD)", "8471", 8, "Nos", 62500.00),
             L("Laptop Backpack 15.6 inch", "4202", 8, "Nos", 1200.00)]
    sub = sum(l[5] for l in lines)
    tax, total = gst_inter(sub)
    specs.append(dict(file="02_technova_TN-26-27-1046_partial.pdf", layout="modern", vendor=V["technova"], lines=lines,
                      meta=[("Invoice #", "TN/26-27/1046"), ("Date", "Nov 24, 2026"), ("Customer PO", "PO-4502"),
                            ("Terms", "Net 45")],
                      subtotal=sub, tax=tax, total=total, bank=BANK["technova"], num_style="western",
                      accent="#0F4C81", terms=["Delivery 2 of 2 against PO-4502. Serial numbers on delivery challan DC-5531."]))

    # 3. EDGE — Split PO over-billing: individually fine, cumulatively exceeds PO & GRN
    lines = [L("Dell Latitude 5450 Laptop (i5, 16GB, 512GB SSD)", "8471", 10, "Nos", 62500.00),
             L("Laptop Backpack 15.6 inch", "4202", 8, "Nos", 1200.00)]
    sub = sum(l[5] for l in lines)
    tax, total = gst_inter(sub)
    specs.append(dict(file="03_technova_TN-26-27-1047_overbilled.pdf", layout="modern", vendor=V["technova"], lines=lines,
                      meta=[("Invoice #", "TN/26-27/1047"), ("Date", "Nov 26, 2026"), ("Customer PO", "PO-4502"),
                            ("Terms", "Net 45")],
                      subtotal=sub, tax=tax, total=total, bank=BANK["technova"], num_style="western",
                      accent="#0F4C81", terms=["Balance supply against PO-4502."]))

    # 4. EDGE — Disguised duplicate: October bill re-sent with reformatted number
    lines = [L("Housekeeping Services - HQ (October 2026)", "998533", 1, "Month", 185000.00),
             L("Pest Control Services (October 2026)", "998531", 1, "Month", 12000.00)]
    sub = sum(l[5] for l in lines)
    tax, total = gst_intra(sub)
    specs.append(dict(file="04_greenleaf_GLF-2026-457_resent.pdf", layout="services", vendor=V["greenleaf"], lines=lines,
                      meta=[("Bill No.", "GLF-2026-457"), ("Bill Date", "03-Nov-2026"),
                            ("Service Period", "October 2026"), ("Work Order", "PO-4503")],
                      subtotal=sub, tax=tax, total=total, bank=BANK["greenleaf"], stamp="PAYMENT REMINDER",
                      terms=["Kindly release the payment at the earliest. Please ignore if already paid."]))

    # 5. Recurring invoice — same vendor, same amount, NEW period: must NOT be flagged duplicate
    lines = [L("Housekeeping Services - HQ (November 2026)", "998533", 1, "Month", 185000.00),
             L("Pest Control Services (November 2026)", "998531", 1, "Month", 12000.00)]
    sub = sum(l[5] for l in lines)
    tax, total = gst_intra(sub)
    specs.append(dict(file="05_greenleaf_GLF-2026-0502_november.pdf", layout="services", vendor=V["greenleaf"], lines=lines,
                      meta=[("Bill No.", "GLF/2026/0502"), ("Bill Date", "30-Nov-2026"),
                            ("Service Period", "November 2026"), ("Work Order", "PO-4503")],
                      subtotal=sub, tax=tax, total=total, bank=BANK["greenleaf"]))

    # 6. EDGE — Bank-detail change (BEC fraud pattern) on an otherwise perfect invoice
    lines = [L("Corrugated Box 5-Ply 18x12x12 inch", "4819", 5000, "Nos", 38.50),
             L("BOPP Packing Tape 48mm x 65m", "3919", 600, "Roll", 42.00)]
    sub = sum(l[5] for l in lines)
    tax, total = gst_inter(sub)
    specs.append(dict(file="06_apex_APX-2026-27-1186_bank_change.pdf", layout="modern", vendor=V["apex"], lines=lines,
                      meta=[("Invoice No", "APX/2026-27/1186"), ("Invoice Date", "21.11.2026"), ("PO Number", "PO-4504"),
                            ("Payment Terms", "30 days")],
                      subtotal=sub, tax=tax, total=total, bank=BANK["apex_fraud"], num_style="indian", accent="#7C2D12",
                      notices=[("IMPORTANT: CHANGE IN BANK DETAILS",
                                "Please note our bank details have changed. Kindly remit this and all future payments",
                                "to the new account below with immediate effect. Old account is no longer operational.")]))

    # 7. EDGE — Scanned, no PO number, GST-inclusive pricing (PO must be inferred)
    lines = [L("Flex Banner Printing 10x4 ft", "4911", 40, "Nos", 1711.00),
             L("Roll-up Standee 6x3 ft with stand", "4911", 15, "Nos", 2478.00)]
    total = sum(l[5] for l in lines)
    specs.append(dict(file="07_kaveri_KPS-112_scanned_no_po.pdf", layout="simple", vendor=V["kaveri"], lines=lines,
                      meta_rows=[("Bill No : KPS/112", "Date : 24/11/26")],
                      summary=[("TOTAL Rs.", total)],
                      footnotes=["* All rates are inclusive of GST @ 18%",
                                 "(Includes CGST 9% Rs. 8,055.00 + SGST 9% Rs. 8,055.00)",
                                 "Rupees One Lakh Five Thousand Six Hundred Ten Only"],
                      subtotal=None, tax=[], total=total, scanned=True))

    # 8. Close-but-not-exact — unit price +1.19% (toll revision): within 2% tolerance, implied PO ref
    lines = [L("FTL Freight Bengaluru to Chennai (32 ft MXL)", "996511", 6, "Trip", 42500.00),
             L("Loading and Unloading Charges", "996719", 6, "Trip", 2500.00)]
    sub = sum(l[5] for l in lines)
    tax, total = gst_intra(sub, 12)
    specs.append(dict(file="08_bluestone_BLS-1123-26_price_variance.pdf", layout="modern", vendor=V["bluestone"], lines=lines,
                      meta=[("Invoice No", "BLS/1123/26"), ("Invoice Date", "28 November 2026"),
                            ("Your Order Ref", "4506"), ("Terms", "Net 30")],
                      subtotal=sub, tax=tax, total=total, bank=BANK["bluestone"], accent="#155E75", num_style="indian",
                      terms=["Freight rate revised w.e.f. 15-Nov-2026 due to NHAI toll increase (circular BLS/OPS/41)."]))

    # 9. Missing critical fields — no invoice number, no invoice date
    lines = [L("Employee Lunch Catering (per plate) - November 2026", "996334", 2400, "Plate", 95.00)]
    sub = sum(l[5] for l in lines)
    tax, total = gst_intra(sub, 5)
    specs.append(dict(file="09_meridian_missing_invoice_number.pdf", layout="classic", vendor=V["meridian"], lines=lines,
                      title="BILL", meta=[("Your PO", "PO-4508"), ("Period", "November 2026")],
                      subtotal=sub, tax=tax, total=total, bank=BANK["meridian"]))

    # 10. Blocked vendor (GST registration cancelled)
    lines = [L("LED Panel Light 2x2 ft 36W", "9405", 120, "Nos", 1150.00)]
    sub = sum(l[5] for l in lines)
    tax, total = gst_intra(sub)
    specs.append(dict(file="10_orion_ORE-2026-220_blocked_vendor.pdf", layout="classic", vendor=V["orion"], lines=lines,
                      meta=[("Invoice No.", "ORE/2026/220"), ("Invoice Date", "18/11/2026"), ("PO No.", "PO-4507")],
                      subtotal=sub, tax=tax, total=total, bank=BANK["orion"]))

    # 11. Unknown vendor, no PO
    lines = [L("AC Servicing - Split Units (Quarterly)", "998719", 24, "Nos", 1500.00),
             L("Gas Top-up R32", "998719", 6, "Nos", 2000.00)]
    sub = sum(l[5] for l in lines)
    tax, total = gst_intra(sub)
    specs.append(dict(file="11_quickfix_QF-0091_unknown_vendor.pdf", layout="modern", vendor=V["quickfix"], lines=lines,
                      meta=[("Invoice No", "QF-0091"), ("Invoice Date", "27/11/2026"), ("Terms", "Due on receipt")],
                      subtotal=sub, tax=tax, total=total, bank=BANK["quickfix"], accent="#4C1D95", num_style="indian"))
    return specs


# ----------------------------------------------------------------------------
# Rendering
# ----------------------------------------------------------------------------
def render_pdf(spec: dict) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle(spec["file"].rsplit(".", 1)[0])
    c.setAuthor(spec["vendor"]["name"])
    LAYOUTS[spec["layout"]](c, spec)
    c.showPage()
    c.save()
    return buf.getvalue()


def degrade_to_scan(pdf_bytes: bytes, seed: int = 7) -> bytes:
    """Rasterise and age the page like a phone/flatbed scan; output is image-only PDF."""
    import numpy as np
    import pypdfium2 as pdfium
    from PIL import Image, ImageFilter

    rnd = random.Random(seed)
    pdf = pdfium.PdfDocument(pdf_bytes)
    img = pdf[0].render(scale=160 / 72).to_pil().convert("L")
    pdf.close()
    img = img.rotate(0.9, resample=Image.BICUBIC, expand=False, fillcolor=245)
    arr = np.asarray(img).astype(np.float32)
    # paper tint gradient + sensor noise
    h, w = arr.shape
    grad = np.linspace(0, 14, w)[None, :].repeat(h, 0)
    rng = np.random.default_rng(seed)
    arr = arr * 0.93 + 10 - grad * 0.4 + rng.normal(0, 7, arr.shape)
    # a few specks
    for _ in range(220):
        y, x = rnd.randrange(h), rnd.randrange(w)
        arr[max(0, y - 1):y + 1, max(0, x - 1):x + 1] = rnd.randrange(60, 140)
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.6))
    jpg = io.BytesIO()
    img.save(jpg, "JPEG", quality=52)
    out = io.BytesIO()
    Image.open(jpg).save(out, "PDF", resolution=160)
    return out.getvalue()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for spec in build_specs():
        pdf = render_pdf(spec)
        if spec.get("scanned"):
            pdf = degrade_to_scan(pdf)
        (OUT / spec["file"]).write_bytes(pdf)
        print(f"  wrote {spec['file']}  ({len(pdf)//1024} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
