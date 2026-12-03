# Demo script — 5-minute video + live interview

## Before you record / before the call

1. Start the app (`run.bat`), open http://localhost:8000.
2. **Process invoices → Reset demo data** (clean ledger, empty dashboard).
3. Policy page: confirm defaults (price tolerance 2%, pacing 450 ms).
4. Have `data/samples/` open in Explorer for the drag-and-drop moment.
5. Close other tabs/notifications. Zoom browser to 90% if the screen is small.

## The 5-minute video (≈ 650 words spoken)

**0:00 – 0:30 · Frame the problem.**
"AP teams open hundreds of PDF invoices a month, find the PO in a spreadsheet, check the numbers and decide. The
expensive mistakes aren't typos — they're duplicates that look different, over-billing that looks fine in isolation,
and fraudulent bank changes on otherwise perfect invoices. Ledgerly takes an invoice and returns a decision with
every step visible. Design principle: AI reads the document, deterministic rules make the money decision."

**0:30 – 1:30 · Happy path (drag `01_sharma…pdf` onto the drop zone).**
Narrate the stages as they light up: "Fingerprinted for duplicate detection… text layer read… fields extracted —
each with a confidence and the evidence it came from… ten validation checks: arithmetic, amount-in-words, GSTIN checksum,
CGST+SGST is right for an intra-state supply… vendor found, bank account matches the master… no duplicates…
matched to PO-4501, prices and quantities match, and the goods receipt confirms delivery — that's a 3-way match.
Approved: posted to the ledger, payment scheduled for the due date to the account *on file*, and an ERP posting file
written." Click the *PO match* tab for two seconds.

**1:30 – 2:30 · Edge case 1 — bank detail change (Run `Perfect match, but bank details changed`).**
"This one is the most dangerous because everything is right — PO, prices, goods receipt. Except it asks us to pay
a new account. That's the business-email-compromise pattern. Watch: every check passes but one — payment blocked,
routed to Treasury, and the next step says call the number in our master, not the one on the invoice. Even the human
override requires confirming the call-back." Type a weak comment → show the error → type a proper one only if time allows.

**2:30 – 3:20 · Edge case 2 — split-PO over-billing (Run `Split PO — cumulative over-billing`).**
"TechNova bills 10 laptops against a PO for 20. In isolation that's fine. But 12 were billed in October. The process
tracks what earlier invoices consumed: 12 + 10 = 22 > 20, and the goods receipt only covers 20. Held for Procurement
with the exact excess and the invoices that consumed the PO." Open the *PO match* tab — the red numbers.

**3:20 – 4:10 · Edge case 3 — scanned bill with no PO (Run `Scanned bill…`).**
"A rotated, noisy scan, GST-inclusive prices, no PO number. The reader deskews and OCRs it. OCR misread the GSTIN — the
checksum repairs it. The total is confirmed by the amount in words — two independent readings agree. Tax is
back-calculated, prices compared to the PO ex-GST, and the PO is inferred from line similarity at 99% against the
vendor's other open PO." Show the extracted-data tab confidence bars.

**4:10 – 4:45 · Duplicate + dashboard (Run `Disguised duplicate`, then open Dashboard).**
"October's bill re-sent with a reformatted number — caught by normalising the number plus amount and service
period; and the recurring November bill with the *same amount* is correctly not flagged." Dashboard: "touchless
rate, money protected, review queue by owner."

**4:45 – 5:00 · Close.**
"74 automated tests and a Scenario Lab that re-verifies every case in a sandbox. Claude is the primary reader when a
key is configured, with a local engine as automatic fallback — so it runs even offline."

## Live interview run order (have this on paper)

1. Reset demo data.
2. Happy path (drag-drop the file — proves it's real input, not a button).
3. Bank-detail change → show human review gate.
4. Split-PO: run the legit partial first (approved, 12+8=20), then the over-billing one (now 10 over).
5. Scanned/no-PO.
6. Duplicate, then recurring November bill.
7. **Interactive moment:** Policy → price tolerance 1 → Save → Runs → Bluestone → Re-run → now held. Reset to 2.
8. Scenario Lab → "11/11 behave as designed."
9. If asked "what if I upload something weird?" — drop the candidate-guide PDF or any random PDF: "not recognised as an invoice", routed to AP.

## Questions to expect — crisp answers

* **Why not let the LLM decide?** Payments need the same answer every time, a reason per decision, and tests per rule.
  The LLM's job is perception; the decision is code you can audit and unit-test.
* **How do you stop hallucinated values?** Schema-constrained output; every critical value grounded against the page
  text; local reader cross-checks the total; arithmetic must reconcile; amount-in-words second reading; low
  confidence → human.
* **What happens when extraction is wrong?** It's caught downstream — totals won't reconcile, PO lines won't match,
  confidence gate holds it. Wrong extraction leads to a hold, not a payment.
* **How would it scale to 10,000 invoices/month?** Queue per tenant, Postgres with row-level locks on PO balances,
  Claude batch API for non-urgent extraction (50% cheaper), OCR workers horizontally. The pipeline is already a queue.
* **Cost per invoice with Claude?** A one-page invoice is a few thousand tokens in and ~1k out — around a cent or two
  per invoice at Opus pricing, versus minutes of analyst time.
* **Why these edge cases?** They're the ones that cost money and that naive automation gets wrong in *both*
  directions: duplicates (false negatives *and* false positives on retainers), over-billing across invoices, fraud on
  perfect invoices, and unreadable/incomplete inputs.
* **What would you do next?** Real inbox integration, learn vendor-specific tolerances from reviewer overrides,
  ERP adapters, extraction eval set from reviewer corrections. (docs/DECISIONS.md)
* **What was hard?** The demo laptop's application-control policy blocked PyMuPDF and ONNX DLLs — so I moved to
  pure-Python PDF parsing and built an OCR provider chain (RapidOCR → Windows OCR → Tesseract) with deskewing.
