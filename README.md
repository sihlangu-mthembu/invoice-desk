# Invoice Desk

**Accounts-payable automation for a South African finance team: an AI model (Amazon Bedrock or Gemini) reads each supplier invoice, plain code checks it, and a person approves only the exceptions. Clean invoices go straight into a Xero bill-import file.**

Python · Amazon Bedrock (Amazon Nova) / Gemini · GitHub Actions with AWS OIDC (no stored keys) · pypdf · Xero CSV import

## The problem
Every company pays supplier invoices, and most still check them by hand: is the VAT right, does the total add up, did we order this, did we receive it, is this the supplier's real bank account? Mistakes cost money, and a changed bank account is the classic invoice fraud.

## How it works
```
supplier invoice (PDF)
   │
   ▼
1. Read      text from the PDF, then an LLM on Amazon Bedrock fills a fixed set of fields
             (supplier, VAT number, invoice number, date, PO, lines, subtotal, VAT, total, bank account)
   │
   ▼
2. Verify    code checks every key value the AI returned really appears on the invoice;
             anything it can't find is flagged EXTRACTION_UNVERIFIED instead of trusted
   │
   ▼
3. Check     deterministic rules, no AI:
             • VAT number is a valid SA format and matches the vendor master
             • VAT is exactly 15%; lines, subtotal, VAT and total add up
             • not a duplicate (same supplier + invoice number)
             • three-way match: a real purchase order, price within 2% of the PO, quantity not more than received
             • bank account matches the vendor master (fraud check)
   │
   ├── clean ───────► out/xero_bills_import_*.csv   (ready for Xero's bill import)
   │
   └── flagged ─────► out/exceptions_*.csv   a reviewer writes APPROVE / REJECT
                            │
                            ▼
                      apply_decisions.py adds approved invoices to the Xero file
```

The AI never decides whether an invoice gets paid. It only reads; the checks are code, and a person signs off every exception.

## Results
50 synthetic invoices in three different layouts, from 8 fictional suppliers. 28 contain one or two planted errors across 9 types; 22 are clean. The answer key (`data/labels.json`) is never read by the pipeline, only by `evaluate.py`.

Same prompt, same checks, two models ([Bedrock report](out/evaluation_bedrock.md), [Gemini report](out/evaluation_gemini.md)):

| Measure | **Amazon Bedrock (Nova Lite)** | Gemini 3.1 Flash-Lite |
|---|---|---|
| Problem invoices stopped for review | **28 of 28** (0 slipped through) | 28 of 28 |
| Clean invoices sent for review by mistake | **0 of 22** | 0 of 22 |
| Planted issues flagged with the right reason | **31 of 31**, all 9 types | 31 of 31 |
| Fields extracted correctly | **500 of 500** | 500 of 500 |
| Time per invoice | **about 1.8 s** | about 8 s (free-tier rate limit) |

Bedrock runs from GitHub Actions through AWS OIDC: no AWS keys are stored anywhere.

The test set is small and synthetic, and the regex baseline also scores 28/28 because it was written for these three layouts. The difference: the AI extractor needs no per-layout rules, and the grounding check stops it inventing a value.

Regex baseline report: [`out/evaluation_rules.md`](out/evaluation_rules.md).

## Run it
```bash
pip install -r requirements.txt
python generate_data.py                  # recreate the sample data (fixed seed)
python run.py --extractor rules          # offline, no AI
python run.py --extractor bedrock        # needs AWS credentials with Bedrock access
python evaluate.py --extractor bedrock
python -m unittest discover tests
```
On GitHub, the **run** workflow does the Bedrock run: [`aws/setup_github_oidc.sh`](aws/setup_github_oidc.sh), run once in AWS CloudShell, creates a role that only this repository can assume and that can only call Bedrock. No AWS access keys exist anywhere.

## Files
| Path | What |
|---|---|
| `invoice_desk/extract.py` | PDF text, Bedrock extractor, regex baseline, grounding check |
| `invoice_desk/checks.py` | The 11 accounts-payable checks |
| `run.py` | Pipeline: extract → verify → check → route; writes results, exceptions and the Xero file |
| `apply_decisions.py` | Exports invoices a reviewer approved |
| `evaluate.py` | Scores a run against the answer key |
| `generate_data.py` | Builds the synthetic suppliers, POs, goods-received notes and invoices |
| `aws/setup_github_oidc.sh` | One-time AWS setup for keyless GitHub Actions |

## Limits
- Synthetic data: real invoices are messier (scans, handwriting, multi-page). Scanned invoices would need OCR (e.g. Amazon Textract) before step 1.
- The regex baseline only knows these three layouts; it is there as an offline fallback and a comparison, not a product.
- Matching PO lines by exact description is strict; real deployments match on item codes.

---
Built by **Sihlangu Mthembu**, with AI assistance (Claude). All companies, people and numbers are fictional. MIT licence.
