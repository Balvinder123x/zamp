# Ledgerly — vendor invoice → reasoned payment decision

**Case study PS‑1 (Finance / AP).** Ledgerly takes a vendor invoice — clean PDF, odd layout or phone-quality scan — and
produces a clear decision: **approve**, **hold** (routed to the person who can fix it) or **reject**. Every step in
between is visible in a live run view, and every decision can be traced to the checks that caused it.

> AI reads the document. Deterministic rules make the money decision. A human approves anything the rules won't.

---

## Run it (2 minutes)

```bash
# Windows: double-click run.bat     macOS / Linux: ./run.sh
# or manually:
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt   # (.venv/bin/pip on mac/linux)
python -m uvicorn app.main:app --port 8000
```

Open **http://localhost:8000** → *Process invoices* → **Run** on any scenario, or drag in your own PDF.

* **No API key needed.** The local engine does extraction offline. Add `ANTHROPIC_API_KEY` to `.env` and Claude
  (vision + schema-constrained output) becomes the primary reader. The local engine stays as the automatic fallback and as a cross-check.
* **Tests:** `python -m pytest` runs 74 tests: rules, extraction on every layout, end-to-end scenarios, API workflows and the
  Claude fallback path.
* **Scenario lab:** a page in the app that re-runs every scenario in an isolated sandbox and checks each decision
  against its expected outcome. It is a regression check you can trigger during a demo.
* **Deploy:** `Dockerfile` + `render.yaml` (Render → New → Blueprint). Works on any Docker host.

## What it does

```
 invoice ─▶ 1 Intake ─▶ 2 Read ─▶ 3 Extract ─▶ 4 Validate ─▶ 5 Vendor ─▶ 6 Duplicates ─▶ 7 PO/GRN match ─▶ 8 Decide ─▶ 9 Act
  (upload,   SHA-256    text layer   AI/layout    arithmetic,   master,     fingerprint +    2-way + 3-way,     worst     post ledger,
   inbox,    finger-    or deskew    engine →     GST rules,    status,     multi-signal     split billing,     effect    ERP file,
   API)      print      + OCR        fields +     dates,        bank        scoring          price/qty tol.,    wins,     schedule pay,
                                     confidence   words-check   account                      PO inference       routed    draft emails
```

Each rule produces a **Check** (`pass / warn / fail`) with an **effect** (`note / hold / reject`), an **owner**
(Treasury, Procurement, Receiving, Vendor Mgmt, Controller, AP, Tax, Vendor) and the **money at risk**.
The decision is a pure function of the checks: any *reject* → REJECTED; any *hold* → ON HOLD, routed by priority
(fraud → duplicate → vendor → tax → procurement → receiving → controller → AP); otherwise APPROVED. The full process map is in
[docs/PROCESS_MAP.md](docs/PROCESS_MAP.md).

## The scenarios

| # | Scenario | Why it is hard | Outcome |
|---|---|---|---|
| ✅ | **Happy path:** Sharma Office Supplies, exact 3-way match | — | Approved, posted, payment scheduled |
| ⚠️ 1 | **Split PO, cumulative over-billing:** TechNova bills 10 laptops on a 20-laptop PO | Fine in isolation. Only tracking what earlier invoices consumed reveals 12 + 10 > 20 | Held → Procurement, with the exact excess |
| ⚠️ 2 | **Disguised duplicate:** GreenLeaf re-sends October's bill, `GLF/2026/0457` → `GLF-2026-457`, new layout | Exact-match rules miss it; "same vendor + same amount" rules false-alarm on monthly retainers | Rejected, citing the original payment |
| ⚠️ 3 | **Bank details changed:** Apex invoice matches PO and goods receipt perfectly, but asks for payment to a new account | Everything passes except one check: the classic payment-diversion (BEC) fraud | Held → Treasury. Call the number *on file*. Reviewer must confirm the call-back |
| ⚠️ 4 | **Scanned, no PO, GST-inclusive:** Kaveri Print, a rotated noisy image | OCR, unreadable digits, tax embedded in prices, PO must be inferred | Approved: PO inferred at 99%, prices compared ex-GST, total confirmed by the amount in words |
| + | Recurring bill, same amount (not a duplicate) · price +1.19% within tolerance · missing invoice no./date · blocked vendor · unknown vendor · non-invoice PDF · corrupted file | Variants that prove the logic is balanced in both directions | See *Scenario lab* |

## Design decisions worth discussing

1. **AI reads, rules decide.** The LLM handles perception: messy layouts, scans, synonyms. Approving a payment needs to be
   reproducible, explainable and testable, so that part is plain code over the extracted data: same invoice + same
   policy = same decision.
2. **Never trust a single reading.** Claude's output is constrained by a JSON schema, then *grounded*. Critical
   values must literally appear on the page or their confidence is cut, which sends them to a human. The local engine
   only accepts a line item if `qty × rate = amount`. The **amount in words** is parsed as an independent second
   reading of the total, and a mismatch is flagged as possible tampering.
3. **Confidence gates money.** A critical field read below the confidence floor holds the invoice. The system says
   "I'm not sure" instead of guessing.
4. **The policy is data.** Tolerances, the approval limit, the 3-way match switch and the PO-inference threshold are editable in the UI.
   Tighten price tolerance to 1% and re-run Bluestone: it moves from approved to held.
5. **Human-in-the-loop where it matters.** Every override needs a written reason, which goes into the audit trail. Approving a bank change
   requires confirming a call-back. Every email is drafted, and a human presses send.
6. **Graceful degradation.** Claude down → local engine. RapidOCR missing → Windows OCR → Tesseract. A corrupted
   file becomes a failed run routed to AP, never a silent drop. The demo machine's application-control policy blocked
   several native libraries; the system was re-architected around that rather than relying on them.

Assumptions, trade-offs and what I'd build next: [docs/DECISIONS.md](docs/DECISIONS.md).

## Project layout

```
app/
  main.py               FastAPI: upload/inbox/API intake, SSE live events, review, policy, dashboard, lab
  db.py                 SQLite store: vendors, POs, GRNs, AP ledger, runs, events, outbox, audit
  pipeline/
    document.py         PDF text layer (pdfplumber) / render + deskew + OCR → layout cells & rows
    extract_local.py    offline extractor: label synonyms, geometry, self-verifying line items, GSTIN repair
    extract_claude.py   Claude extractor: native PDF/image input, JSON schema, grounding
    validate.py         completeness, arithmetic, amount-in-words, GSTIN checksum, place-of-supply tax type, dates
    vendor.py           vendor identification, status, identity consistency, bank-account verification
    duplicates.py       file fingerprint + multi-signal duplicate scoring
    po_match.py         explicit/implied/inferred PO, line matching, price & qty tolerance, split billing, 3-way
    decide.py           decision, routing, next actions, drafted communications
    runner.py           orchestration, event streaming, posting, ERP export
static/                 no-build single-page UI (dashboard, live run view, review queue, master data, policy, lab)
data/seed/*.csv         the "spreadsheet" side: vendor master, POs, GRNs, AP ledger history
data/samples/           11 generated invoices (scripts/generate_samples.py) + manifest with expected outcomes
tests/                  74 tests
```

All companies, people, GSTINs and bank accounts are fictional (GSTINs carry valid checksums so the validation is real).
