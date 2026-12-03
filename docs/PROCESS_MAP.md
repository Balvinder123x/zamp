# Process map

Drawn before building (the guide's step 1) and kept in sync with the code.

```mermaid
flowchart TD
    A[Invoice arrives<br/>upload · AP inbox folder · POST /api/runs] --> B[1 Intake<br/>store file, SHA-256 fingerprint]
    B --> C{2 Read: text layer?}
    C -- yes --> D[pdfplumber word boxes]
    C -- no, scan/image --> E[render → deskew → contrast → OCR]
    D --> F[layout cells & rows]
    E --> F
    F --> G{3 Extract: Claude configured?}
    G -- yes --> H[Claude: native PDF/image → JSON schema<br/>grounded against page text]
    G -- no / API error --> I[local engine: labels + geometry<br/>line item only if qty×rate=amount]
    H --> J[invoice + per-field confidence + evidence]
    I --> J
    J --> K[4 Validate]
    K --> L[5 Vendor & bank]
    L --> M[6 Duplicates]
    M --> N[7 PO & GRN match]
    N --> O{8 Decide: worst effect}
    O -- any reject --> R[REJECTED<br/>return to vendor / close]
    O -- any hold --> S[ON HOLD<br/>routed to owner by priority]
    O -- none --> T[APPROVED]
    T --> U[9 Act: post ledger, update PO balance,<br/>ERP file, schedule NEFT to account ON FILE]
    S --> V[drafted internal / vendor email<br/>review queue]
    R --> V
    V --> W{Human review<br/>reason mandatory}
    W -- approve --> U
    W -- reject --> X[closed, audited]
```

## Decision points (what each stage can do to the outcome)

| Stage | Check | Fails → effect | Owner |
|---|---|---|---|
| Validate | Recognised as an invoice | reject | AP |
| | Invoice number + date present (GST Rule 46) | reject | Vendor (return) |
| | Critical fields read ≥ confidence floor | hold | AP |
| | qty × rate = amount on every line | hold | AP |
| | lines → sub-total → + tax → total | hold | AP |
| | Amount in words = figure | hold | AP |
| | Vendor GSTIN format + checksum | hold | Tax |
| | CGST+SGST (intra-state) vs IGST (inter-state) | hold | Tax |
| | Billed to our GSTIN; date not future/stale | hold | AP |
| Vendor | In vendor master (GSTIN, else fuzzy name) | reject | Vendor Mgmt |
| | Status ACTIVE | reject | Vendor Mgmt |
| | Name/GSTIN consistent | hold | Fraud desk |
| | Payee bank account = account on file | **hold + payment block** | Treasury & Fraud |
| Duplicates | Same file bytes already approved/pending | reject | AP Lead |
| | Multi-signal score ≥ 0.8 (number, amount, period, date) | reject | AP Lead |
| | Score 0.5–0.8 | hold | AP Lead |
| PO match | PO quoted exists / resolves / can be inferred (≥ 80%, clear lead) | hold | Procurement |
| | PO belongs to vendor, is open | hold | Procurement |
| | Every invoice line on the PO | hold | Procurement |
| | Unit price ≤ PO + tolerance (ex-GST) | hold (within tol. → note) | Procurement |
| | Billed-to-date qty ≤ ordered (split billing) | hold | Procurement |
| | Billed-to-date qty ≤ received (3-way) | hold | Receiving |
| | Billed-to-date value ≤ PO value + tolerance | hold | Procurement |
| Decide | Total ≤ auto-approval limit | hold | Finance Controller |
