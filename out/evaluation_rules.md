# Invoice Desk evaluation: rules extractor

Model: n/a (rules) · 50 invoices · 0.1 s in total · run 2026-12-26T21:39:54+00:00

## Routing (the decision that matters)

- **28 of 28 problem invoices** were stopped for review; **0 slipped through**.
- **0 of 22 clean invoices** were sent for review unnecessarily.
- 22 clean invoices went straight to the Xero import file.

## By planted issue

| Issue | Planted | Flagged with the right reason |
| --- | --- | --- |
| BANK_DETAILS_CHANGED | 3 | 3 |
| DUPLICATE | 3 | 3 |
| INVALID_VAT_NUMBER | 3 | 3 |
| NO_PO | 3 | 3 |
| PRICE_ABOVE_PO | 4 | 4 |
| QTY_NOT_RECEIVED | 3 | 3 |
| TOTAL_MATH | 3 | 3 |
| VAT_MATH | 4 | 4 |
| VAT_NUMBER_MISMATCH | 5 | 5 |

Other flags raised (not the planted issue): QTY_NOT_RECEIVED: INV_017.pdf, INV_042.pdf, INV_048.pdf

## Extraction accuracy

| Field | Correct |
| --- | --- |
| supplier | 50/50 |
| vat_number | 50/50 |
| invoice_number | 50/50 |
| invoice_date | 50/50 |
| po_number | 50/50 |
| subtotal | 50/50 |
| vat | 50/50 |
| total | 50/50 |
| account_number | 50/50 |
| lines | 50/50 |
