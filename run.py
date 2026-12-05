"""Process every invoice in data/invoices: extract, verify, check, then route.

Clean invoices go straight to a Xero bill-import file. Anything flagged goes to out/exceptions.csv,
where a reviewer writes APPROVE or REJECT; apply_decisions.py then exports the approved ones.

Usage:
  python run.py --extractor bedrock [--region eu-north-1] [--model ID]   # AI extraction on Amazon Bedrock
  python run.py --extractor rules                                       # offline regex baseline
"""
import argparse
import csv
import datetime as dt
import json
import pathlib
import time

from invoice_desk.checks import REASONS, _key, check
from invoice_desk.extract import BedrockExtractor, GeminiExtractor, pdf_text, rules_extract, verify_grounding

ROOT = pathlib.Path(__file__).resolve().parent
OUT = ROOT / "out"
read = lambda n: list(csv.DictReader(open(ROOT / "data" / n, encoding="utf-8")))


def xero_rows(inv, vendor_terms):
    due = dt.date.fromisoformat(inv["invoice_date"]) + dt.timedelta(days=int(vendor_terms or 30))
    return [{"*ContactName": inv["supplier"], "*InvoiceNumber": inv["invoice_number"],
             "*InvoiceDate": inv["invoice_date"], "*DueDate": due.isoformat(), "Description": l["description"],
             "*Quantity": l["quantity"], "*UnitAmount": f"{l['unit_price']:.2f}", "*AccountCode": "400",
             "*TaxType": "15% (VAT on Expenses)", "Currency": "ZAR", "Reference": inv["po_number"]}
            for l in inv["lines"]]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--extractor", choices=["bedrock", "gemini", "rules"], default="bedrock")
    ap.add_argument("--region")
    ap.add_argument("--limit", type=int, default=0, help="only the first N invoices (a quick probe)")
    ap.add_argument("--model")
    a = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    extract = {"bedrock": lambda: BedrockExtractor(a.region, a.model), "gemini": lambda: GeminiExtractor(a.model),
               "rules": lambda: rules_extract}[a.extractor]()
    vendors, pos, grns = read("vendors.csv"), read("purchase_orders.csv"), read("goods_received.csv")
    seen, results, xero, exceptions = [], [], [], []
    started = time.time()
    pdfs = sorted((ROOT / "data" / "invoices").glob("*.pdf"))
    for pdf in pdfs[: a.limit or None]:
        text = pdf_text(pdf)
        t0 = time.time()
        try:
            inv = extract(text)
            err = None
        except Exception as e:
            inv, err = None, f"{type(e).__name__}: {e}"[:300]
        secs = round(time.time() - t0, 2)
        if inv is None:
            issues, unverified = ["EXTRACTION_FAILED"], []
            inv = {"supplier": "", "invoice_number": "", "total": None}
        else:
            unverified = verify_grounding(inv, text)
            issues = check(inv, vendors, pos, grns, seen, unverified)
            seen.append({"supplier_key": _key(inv["supplier"]), "invoice_number": inv["invoice_number"]})
        row = {"file": pdf.name, "supplier": inv["supplier"], "invoice_number": inv["invoice_number"],
               "total": inv["total"], "issues": issues, "unverified_fields": unverified, "extract_seconds": secs,
               "error": err, "extracted": inv}
        results.append(row)
        if issues:
            exceptions.append({"file": pdf.name, "supplier": inv["supplier"], "invoice_number": inv["invoice_number"],
                               "total": inv["total"], "flags": "; ".join(issues),
                               "why": " | ".join(REASONS.get(i, i) for i in issues), "decision": "", "reviewer_note": ""})
        else:
            terms = next((v["payment_terms_days"] for v in vendors if _key(v["name"]) == _key(inv["supplier"])), 30)
            xero += xero_rows(inv, terms)
        print(f"{pdf.name}: {', '.join(issues) or 'clean'} ({secs}s){' ' + err if err else ''}", flush=True)
        if err and a.extractor == "bedrock" and not getattr(extract, "model", None):
            break  # no model works at all: stop instead of failing 50 times
    meta = {"extractor": a.extractor, "model": getattr(extract, "model", None), "region": getattr(extract, "region", None), "model_attempts": getattr(extract, "tried", []),
            "invoices": len(results), "clean": len(results) - len(exceptions), "exceptions": len(exceptions),
            "seconds_total": round(time.time() - started, 1), "run_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    (OUT / f"results_{a.extractor}.json").write_text(json.dumps({"meta": meta, "results": results}, indent=1), encoding="utf-8")
    for name, rows in ((f"exceptions_{a.extractor}.csv", exceptions), (f"xero_bills_import_{a.extractor}.csv", xero)):
        with open(OUT / name, "w", newline="", encoding="utf-8") as f:
            if rows:
                w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    print(json.dumps(meta))


if __name__ == "__main__":
    main()
