# Assumptions, trade-offs, limitations, next steps

## Assumptions (the brief leaves these open — each is a choice I can defend)

| Area | Assumption | Why |
|---|---|---|
| Company | Mid-size Indian retailer (Brightline Retail, Bengaluru, GSTIN 29…) paying INR invoices | Makes GST rules real: place-of-supply tax type, GSTIN checksum, Rule 46 mandatory fields, input-tax-credit risk |
| "Spreadsheet" of POs | CSVs in `data/seed/` loaded into SQLite (vendor master, POs + lines, goods receipts, AP ledger history) | Mirrors the brief; swapping to a live ERP/Sheets read is an adapter, not a redesign |
| Matching standard | 3-way match (invoice ↔ PO ↔ goods receipt) by default, switchable to 2-way | 3-way is the AP control that stops paying for goods never delivered |
| Tolerances | Unit price +2%, PO value +2%, quantity 0%, auto-approval ≤ ₹10 L | Typical starting points; all editable on the Policy page |
| Cheaper than PO | Under-billing passes | Paying less than agreed isn't a control failure |
| Inferred PO | Auto-accepted only at ≥ 80% confidence **and** a 15-point lead over the next candidate | Ambiguity goes to a human; a single clear match does not |
| Inclusive pricing | When the invoice says rates include GST, compare to the PO ex-GST | Otherwise every inclusive invoice looks 18% over the PO |
| Duplicates | Look back 120 days; recurring invoices with a different service period are *not* duplicates | Avoids the false alarm that makes AP teams switch duplicate checks off |
| Bank details | Pay only the account in the vendor master, never the one printed on an invoice | Standard BEC control; changes go through Vendor Management with a call-back |
| Ledger posting | Approved = posted + payment scheduled for the due date (invoice date + vendor terms if none printed) | Gives the decision a real, inspectable output |
| Email | Drafted automatically, sent by a human (written to `.eml`) | Anything leaving the company stays human-approved |

## Trade-offs I made deliberately

* **Rules engine over an LLM judge.** An LLM could "decide" — but finance needs the same answer every time, a reason
  per decision and unit tests per rule. The LLM is used where it is strongest: reading.
* **Local engine always runs.** Even with Claude, the local reader runs for grounding and a cross-check on the total.
  It costs ~100 ms and catches hallucinations.
* **SQLite + single worker.** One invoice at a time keeps ledger updates (PO consumption) strictly ordered — two
  partial invoices against the same PO can never both "see" the same remaining balance. Postgres + row locks would be
  the scale-out path.
* **No-build frontend.** Plain ES modules: nothing to compile, nothing to break during a live demo.
* **Demo pacing.** Real processing takes ~0.2 s for a text PDF; the live view enforces 450 ms per stage so a human can
  follow it. Set to 0 on the Policy page for full speed. The Scenario Lab always runs at full speed.

## Known limitations (honest list)

* The local extractor is general (synonyms + geometry + arithmetic self-checks) but rule-based: a radically new
  layout may need Claude (which is why Claude is the primary path when configured). The *validation* layer — not
  the extractor — is what stops a bad read from being paid.
* Multi-line item descriptions and multi-page line tables are read by Claude; the local engine takes the first line.
* Windows' built-in OCR misreads some bold digits on poor scans; the pipeline compensates (amount in words, CGST =
  SGST mirroring, derived totals) and lowers confidence rather than guessing.
* Single currency (INR); credit notes and advance adjustments are out of scope.

## What I'd build next (in order)

1. **Real inbox** — IMAP/Graph API poller feeding the existing inbox channel; reply threading for vendor emails.
2. **Learning from reviewers** — when a human approves a held variance for a vendor repeatedly, propose a
   vendor-specific tolerance (the human still accepts the rule change).
3. **Vendor-statement reconciliation** — monthly statement vs ledger to catch missed or double payments.
4. **ERP adapters** — Tally / SAP / NetSuite posting instead of the JSON export.
5. **Field-level feedback loop** — reviewer corrections stored as labelled examples to evaluate extraction accuracy
   per vendor over time (an eval set, not just anecdotes).
