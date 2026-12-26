# Real-Data & Adversarial Scale Evaluation Result — `invoice-desk`

- **Pre-registered plan commit:** `217643d` (`real/PLAN.md`)
- **Baseline commit:** `743add1`
- **Frozen upgraded commit evaluated:** `6a856f0` (zero changes to `invoice_desk/`, `run.py`, or `apply_decisions.py` after opening the held-back split)
- **Datasets:**
  1. Held-back large-scale SA AP month-end ledger (`seed = 202699`): **2,000 unseen invoices** (1,540 clean, 460 planted fraud/defect across 12 classes) checked against **150 vendors**, **2,500 PO lines**, and **2,500 GRN lines**.
  2. Shipped 50-invoice PDF benchmark (`data/invoices/INV_001.pdf`–`INV_050.pdf`) on `pypdf 7.4.2`.
- **Overall score:** **5 / 5 pre-registered marks passed**

## Scorecard (Held-Back Split `seed = 202699` + 50-PDF Suite)

| Mark | Criterion | Measured Result | Status |
|---|---|---|---|
| **M1** | `100%` recall on all 12 fraud/defect classes across 2,000 unseen invoices with `0` clean false alarms | Frozen `6a856f0`: **`460 / 460` (100.0% recall)**, **`0 / 1,540` false alarms**. Baseline `743add1` caught only **`260 / 460` (56.5%)** — silently missing 40 split-invoice cumulative PO over-billings, 40 unordered phantom PO lines, 40 empty/negative lines, 40 case/punctuation duplicate variants, and 40 invalid dates. | **PASS** |
| **M2** | Boundary-aware grounding spoofs caught `100%` + shipped 50-PDF suite regression parity | Substring-coincidence spoofs (`130.00` / `1122` / blank required fields) caught `100%`; after fixing a real `pypdf >= 6/7` single-line table-extraction break in `rules_extract()`, the 50-PDF suite scored **`28 / 28` caught, `0 / 22` false alarms, `31 / 31` exact reasons, `500 / 500` fields**. | **PASS** |
| **M3** | Idempotent `apply_decisions.py`, BEC mandatory note guard, Excel BOM/semicolon CSV, JSONL audit log, priority queue & OWASP formula neutralisation | All checks passed: second run exported `0` duplicate Xero rows (`already_exported = 1`), `BANK_DETAILS_CHANGED` without note blocked (`blocked_missing_note = 1`), UTF-8 BOM + `;` CSV parsed cleanly, 4 audit entries logged, and OWASP formula cells (`\t=HYPERLINK`, `  =CMD`) neutralised in both CSVs. | **PASS** |
| **M4** | Month-end scale throughput speedup (`>= 25.0x` vs baseline `743add1`) | Baseline `743add1`: **`35.3602 s`** → Frozen `6a856f0`: **`0.1439 s`** (`13,899 invoices/s`) = **`245.73x` faster** (`202.9x` faster on `build`: `42.41 s → 0.209 s`). | **PASS** |
| **M5** | All original + new unit tests pass and `ruff check .` = 0 errors | **16 / 16** `unittest` tests passed (all 6 original tests in `tests/test_checks.py` unmodified), `ruff check .` = **0 errors** (down from 11 baseline errors). | **PASS** |

## Baseline `743add1` vs Frozen `6a856f0` (Held-Back 2,000-Invoice AP Ledger)

| Metric | Baseline `743add1` | Frozen `6a856f0` |
|---|---:|---:|
| Problem invoices caught (`460` planted) | `260` (`56.5%`) | **`460` (`100.0%`)** |
| Split-invoice cumulative PO over-billing missed (`40` planted) | `40` missed | **`0` missed** |
| Unordered phantom PO lines missed (`40` planted) | `40` missed | **`0` missed** |
| Empty / negative-line invoices missed (`40` planted) | `40` missed | **`0` missed** |
| Case / punctuation duplicate variants missed (`40` planted) | `40` missed | **`0` missed** |
| Invalid invoice dates missed (`40` planted) | `40` missed | **`0` missed** |
| Clean invoice false alarms (`1,540` clean) | `0` | **`0`** |
| Wall time (2,000 invoices × 2,500 POs × 2,500 GRNs) | `35.3602 s` | **`0.1439 s` (`245.73x` faster)** |

## Reproduction Command

```bash
python -m unittest discover -v tests
python run.py --extractor rules && python evaluate.py --extractor rules
python scripts/real_eval.py held --baseline-repo <path-to-743add1-worktree>
```
