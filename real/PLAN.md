# Real-Data & Adversarial Scale Evaluation Plan — `invoice-desk`

**Pre-registered before code changes on commit `743add1` (2026-12-26).**

## 1. Objective & Evaluation Datasets

Harden `invoice-desk` against real-world South African accounts-payable fraud, grounding spoofs, duplicate Xero exports, Excel CSV breakage, and $O(N^2)$ month-end bottlenecks while keeping 100% parity on the 50-invoice PDF suite (`data/invoices/INV_001.pdf`–`INV_050.pdf`).

- **Shipped 50-invoice PDF suite (`data/invoices/*.pdf`):** Must maintain **28/28** problem invoices caught, **0/22** clean false alarms, **31/31** exact planted reasons, and **500/500** extracted fields under `run.py --extractor rules` + `evaluate.py --extractor rules`.
- **Large-scale SA AP month-end stress corpus (2,000 invoices × 150 vendors × 2,500 PO lines × 2,500 GRN lines per split):**
  - **Building split (`seed = 202601`):** 2,000 invoices with clean invoices + 12 real-world AP fraud & edge-case classes — used during development.
  - **Held-back split (`seed = 202699`):** 2,000 unseen invoices (disjoint vendor IDs, PO numbers, invoice numbers, amounts, and planted fraud cases) — **never evaluated until the upgraded code is frozen and committed**.
- **Rule:** After running the held-back evaluation once on the frozen commit, no source code in `invoice_desk/`, `run.py`, or `apply_decisions.py` may be retuned. Every pass and miss is reported verbatim in `real/RESULT.md`.

## 2. Production Failure Modes Identified at Baseline `743add1`

1. **Split-invoice cumulative PO over-billing (`invoice_desk/checks.py:55-61`):** Only compares each invoice's line quantity against `quantity_received` in isolation; two separate invoices of `6 + 6 = 12` against `10` received both pass as clean.
2. **Phantom / unordered line items, negative quantities/prices, and empty zero-value invoices (`invoice_desk/checks.py:45-61`):** Lines not on the PO silently skip `PRICE_ABOVE_PO`; `lines=[]` with `0/0/0` totals and negative offset lines pass unchecked; missing/malformed `invoice_date` crashes `run.py` (`xero_rows`).
3. **Variant duplicate invoice bypasses (`invoice_desk/checks.py:51`):** Exact string equality misses case/whitespace/punctuation variants (`"INV-0042"` vs `"inv 0042"` vs `" 01-00042 "`), and blank `invoice_number` collides falsely in `seen`.
4. **Substring-coincidence grounding bypasses (`invoice_desk/extract.py:150-165`):** `30.00` matches inside `230.00` (no numeric boundary check), and missing/empty required fields skip grounding silently.
5. **Double-payment, BEC fraud, Excel CSV crashes, and formula injection in `apply_decisions.py` & `run.py`:**
   - Running `apply_decisions.py` twice appends the same approved invoices into Xero twice (double payment).
   - Approving `BANK_DETAILS_CHANGED` (BEC fraud) succeeds with an empty `reviewer_note`.
   - Excel UTF-8 BOM (`\ufeff`) and SA semicolon (`;`) CSVs crash `apply_decisions.py`.
   - Zero OWASP CSV formula neutralization on `exceptions_*.csv` or `xero_bills_import_*.csv`; no persistent decision audit log despite docstring claims.
   - Exceptions are emitted in filename order instead of prioritized by fraud severity and Rand at stake.
6. **$O(N^2)$ linear scans (`invoice_desk/checks.py`):** Every invoice linearly scans `vendors`, `seen`, `pos`, and `grns` with repeated regex `_key()` calls.

## 3. Pre-Registered Marks (Evaluated on Held-Back Split `seed = 202699` + 50-PDF Suite)

| # | Mark | Pass Criterion |
|---|---|---|
| M1 | **Adversarial AP fraud & edge-case recall on 2,000 unseen invoices** | `100%` recall on all unseen planted fraud/defect classes (split-invoice cumulative PO over-billing, unordered PO line items, negative/zero-line invoices, case/punctuation duplicate variants, invalid dates, plus all 9 original defect types) with **`0` false alarms** on clean held-back invoices (while baseline `743add1` misses the new fraud classes). |
| M2 | **Boundary-aware grounding & shipped 50-PDF regression parity** | Substring-coincidence grounding spoofs (`30.00` inside `230.00`, blank required fields) caught `100%` with `0` false alarms on valid PDFs; `run.py --extractor rules` + `evaluate.py --extractor rules` maintains **28/28** caught, **0/22** false alarms, **31/31** reasons, and **500/500** fields. |
| M3 | **Safe human-in-the-loop `apply_decisions.py` & CSV hardening** | `100%` pass on: idempotent re-runs (running twice exports 0 duplicate Xero rows), mandatory reviewer note when approving `BANK_DETAILS_CHANGED` (blocked if blank), Excel UTF-8 BOM + SA semicolon CSV reading, persistent decision audit log, priority-ranked exception queue (`CRITICAL` before `HIGH` before `MEDIUM`, unknown/largest Rand first), and OWASP CSV formula neutralization on both `exceptions_*.csv` and `xero_bills_import_*.csv`. |
| M4 | **Month-end scale throughput speedup (`>= 25.0x` faster)** | Checking all 2,000 unseen held-back invoices against 150 vendors, 2,500 PO lines, and 2,500 GRN lines is **`>= 25.0x` faster** than baseline commit `743add1` on the same machine. |
| M5 | **Clean tests & zero lint errors** | All original tests in `tests/test_checks.py` pass unmodified, all new tests pass, and `ruff check .` reports 0 errors. |
