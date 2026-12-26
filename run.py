"""Process every invoice in data/invoices: extract, verify, check, then route.

Clean invoices go straight to a Xero bill-import file. Anything flagged goes to out/exceptions.csv
(prioritised by fraud/control severity and Rand at stake), where a reviewer writes APPROVE or REJECT;
apply_decisions.py then exports the approved ones idempotently.

Usage:
  python run.py --extractor bedrock [--region eu-north-1] [--model ID]   # AI extraction on Amazon Bedrock
  python run.py --extractor rules                                       # offline regex baseline
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import pathlib
import time

from invoice_desk.checks import (
    PRIORITY_RANK,
    REASONS,
    APIndex,
    _key,
    check,
    priority_for,
    safe_csv_cell,
    says_bank_changed,
    valid_iso_date,
)
from invoice_desk.extract import (
    BedrockExtractor,
    GeminiExtractor,
    pdf_text,
    rules_extract,
    verify_grounding,
)

ROOT = pathlib.Path(__file__).resolve().parent
OUT = ROOT / "out"


def read(name: str, data_dir: pathlib.Path | None = None) -> list[dict]:
    path = (data_dir or (ROOT / "data")) / name
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def xero_rows(inv: dict, vendor_terms) -> list[dict]:
    inv_date = inv.get("invoice_date")
    if not valid_iso_date(inv_date):
        raise ValueError(f"Invalid invoice_date for Xero export: {inv_date!r}")
    due = dt.date.fromisoformat(inv_date) + dt.timedelta(days=int(vendor_terms or 30))
    rows = []
    for line in inv["lines"]:
        raw = {
            "*ContactName": inv["supplier"],
            "*InvoiceNumber": inv["invoice_number"],
            "*InvoiceDate": inv_date,
            "*DueDate": due.isoformat(),
            "Description": line["description"],
            "*Quantity": line["quantity"],
            "*UnitAmount": f"{float(line['unit_price']):.2f}",
            "*AccountCode": "400",
            "*TaxType": "15% (VAT on Expenses)",
            "Currency": "ZAR",
            "Reference": inv.get("po_number", ""),
        }
        rows.append({k: safe_csv_cell(v) for k, v in raw.items()})
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--extractor", choices=["bedrock", "gemini", "rules"], default="bedrock")
    ap.add_argument("--region")
    ap.add_argument("--limit", type=int, default=0, help="only the first N invoices (a quick probe)")
    ap.add_argument("--model")
    a = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    extract = {
        "bedrock": lambda: BedrockExtractor(a.region, a.model),
        "gemini": lambda: GeminiExtractor(a.model),
        "rules": lambda: rules_extract,
    }[a.extractor]()
    vendors, pos, grns = read("vendors.csv"), read("purchase_orders.csv"), read("goods_received.csv")
    index = APIndex(vendors, pos, grns)
    seen, results, xero, exceptions = [], [], [], []
    started = time.time()
    pdfs = sorted((ROOT / "data" / "invoices").glob("*.pdf"))
    for pdf in pdfs[: a.limit or None]:
        text = pdf_text(pdf)
        t0 = time.time()
        try:
            inv = extract(text)
            err = None
        except Exception as e:  # noqa: BLE001 - capture any extractor failure as an exception row
            inv, err = None, f"{type(e).__name__}: {e}"[:300]
        secs = round(time.time() - t0, 2)
        if inv is None:
            issues, unverified = ["EXTRACTION_FAILED"], []
            inv = {"supplier": "", "invoice_number": "", "total": None}
        else:
            unverified = verify_grounding(inv, text)
            issues = check(inv, vendors, pos, grns, seen, unverified, index=index, today=dt.datetime.now(dt.UTC).astimezone().date())
            if says_bank_changed(text) and "BANK_DETAILS_CHANGED" not in issues:
                issues.append("BANK_DETAILS_CHANGED")
            index.record(inv, is_duplicate="DUPLICATE" in issues)
            seen.append(
                {
                    "supplier_key": _key(inv["supplier"]),
                    "invoice_number": inv["invoice_number"],
                    "po_number": inv.get("po_number", ""),
                    "lines": inv.get("lines") or [],
                }
            )
        row = {
            "file": pdf.name,
            "supplier": inv["supplier"],
            "invoice_number": inv["invoice_number"],
            "total": inv["total"],
            "issues": issues,
            "unverified_fields": unverified,
            "extract_seconds": secs,
            "error": err,
            "extracted": inv,
        }
        results.append(row)
        if issues:
            prio = priority_for(issues)
            exceptions.append(
                {
                    "priority": prio,
                    "file": safe_csv_cell(pdf.name),
                    "supplier": safe_csv_cell(inv["supplier"]),
                    "invoice_number": safe_csv_cell(inv["invoice_number"]),
                    "total": inv["total"],
                    "flags": "; ".join(issues),
                    "why": " | ".join(REASONS.get(i, i) for i in issues),
                    "decision": "",
                    "reviewer_note": "",
                }
            )
        else:
            vendor = index.vendors_by_key.get(_key(inv["supplier"]))
            terms = vendor["payment_terms_days"] if vendor else 30
            xero += xero_rows(inv, terms)
        print(f"{pdf.name}: {', '.join(issues) or 'clean'} ({secs}s){' ' + err if err else ''}", flush=True)
        if err and a.extractor == "bedrock" and not getattr(extract, "model", None):
            break  # no model works at all: stop instead of failing 50 times

    # Rank exceptions: CRITICAL -> HIGH -> MEDIUM; unknown totals first within priority, then largest Rand
    exceptions.sort(
        key=lambda r: (
            PRIORITY_RANK.get(r["priority"], 9),
            0 if r["total"] is None else 1,
            -(float(r["total"]) if r["total"] is not None else 0.0),
            r["file"],
        )
    )

    meta = {
        "extractor": a.extractor,
        "model": getattr(extract, "model", None),
        "region": getattr(extract, "region", None),
        "model_attempts": getattr(extract, "tried", []),
        "invoices": len(results),
        "clean": len(results) - len(exceptions),
        "exceptions": len(exceptions),
        "seconds_total": round(time.time() - started, 1),
        "run_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
    }
    (OUT / f"results_{a.extractor}.json").write_text(
        json.dumps({"meta": meta, "results": results}, indent=1),
        encoding="utf-8",
    )
    for name, rows in ((f"exceptions_{a.extractor}.csv", exceptions), (f"xero_bills_import_{a.extractor}.csv", xero)):
        with (OUT / name).open("w", newline="", encoding="utf-8") as f:
            if rows:
                w = csv.DictWriter(f, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)
    print(json.dumps(meta))


if __name__ == "__main__":
    main()
