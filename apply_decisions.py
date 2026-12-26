"""After a reviewer has marked out/exceptions_<extractor>.csv (decision = APPROVE or REJECT),
append the approved invoices to the Xero import file idempotently and log every decision.

Safeguards:
- Supports Excel UTF-8 BOM and semicolon-delimited CSVs.
- Idempotent: never re-exports an invoice already present in the Xero file or decision log.
- Fraud guard: approving BANK_DETAILS_CHANGED requires a non-empty reviewer_note (>= 5 chars).
- Audit log: appends every processed decision to out/decisions_log_<extractor>.jsonl.

Usage:  python apply_decisions.py --extractor bedrock
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import pathlib

from invoice_desk.checks import _inv_num_key, _key
from run import OUT, ROOT, read, xero_rows

XERO_FIELDNAMES = [
    "*ContactName",
    "*InvoiceNumber",
    "*InvoiceDate",
    "*DueDate",
    "Description",
    "*Quantity",
    "*UnitAmount",
    "*AccountCode",
    "*TaxType",
    "Currency",
    "Reference",
]


def _read_decisions_csv(path: pathlib.Path) -> list[dict]:
    """Read exceptions CSV tolerating UTF-8 BOM, Windows cp1252, and semicolon delimiters."""
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    first_line = next((line for line in text.splitlines() if line.strip()), "")
    delim = ";" if first_line.count(";") > first_line.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    rows = []
    for row in reader:
        cleaned = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k is not None}
        rows.append(cleaned)
    return rows


def _already_exported_keys(xero_path: pathlib.Path, log_path: pathlib.Path) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    if xero_path.exists() and xero_path.stat().st_size > 0:
        with xero_path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                sup = _key(str(row.get("*ContactName", "")).lstrip("'"))
                inv_no = _inv_num_key(str(row.get("*InvoiceNumber", "")).lstrip("'"))
                if sup and inv_no:
                    keys.add((sup, inv_no))
    if log_path.exists():
        with log_path.open(encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                rec = json.loads(line)
                if rec.get("status") == "exported":
                    sup = _key(rec.get("supplier", ""))
                    inv_no = _inv_num_key(rec.get("invoice_number", ""))
                    if sup and inv_no:
                        keys.add((sup, inv_no))
    return keys


def apply_decisions(
    extractor: str = "bedrock",
    *,
    out_dir: pathlib.Path = OUT,
    data_dir: pathlib.Path | None = None,
) -> dict:
    results_path = out_dir / f"results_{extractor}.json"
    exc_path = out_dir / f"exceptions_{extractor}.csv"
    xero_path = out_dir / f"xero_bills_import_{extractor}.csv"
    log_path = out_dir / f"decisions_log_{extractor}.jsonl"

    results = {r["file"]: r for r in json.loads(results_path.read_text(encoding="utf-8"))["results"]}
    vendors = read("vendors.csv", data_dir=data_dir or (ROOT / "data"))
    vendor_terms = {_key(v["name"]): v.get("payment_terms_days", 30) for v in vendors}
    decisions = _read_decisions_csv(exc_path)
    exported_keys = _already_exported_keys(xero_path, log_path)

    new_xero_rows: list[dict] = []
    audit_entries: list[dict] = []
    counts = {"exported": 0, "already_exported": 0, "rejected": 0, "blocked_missing_note": 0, "pending": 0}
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")

    for d in decisions:
        decision = d.get("decision", "").strip().upper()
        fname = d.get("file", "").lstrip("'")
        note = d.get("reviewer_note", "").strip()
        flags = d.get("flags", "")

        if decision not in ("APPROVE", "REJECT"):
            counts["pending"] += 1
            continue

        rec_row = results.get(fname)
        if rec_row is None:
            continue
        inv = rec_row["extracted"]
        sup_key = _key(inv.get("supplier", ""))
        inv_key = _inv_num_key(inv.get("invoice_number", ""))

        if decision == "REJECT":
            counts["rejected"] += 1
            status = "rejected"
        elif "BANK_DETAILS_CHANGED" in flags and len(note) < 5:
            counts["blocked_missing_note"] += 1
            status = "blocked_missing_note"
        elif sup_key and inv_key and (sup_key, inv_key) in exported_keys:
            counts["already_exported"] += 1
            status = "already_exported"
        else:
            terms = vendor_terms.get(sup_key, 30)
            new_xero_rows += xero_rows(inv, terms)
            if sup_key and inv_key:
                exported_keys.add((sup_key, inv_key))
            counts["exported"] += 1
            status = "exported"

        audit_entries.append(
            {
                "logged_at": now,
                "file": fname,
                "supplier": inv.get("supplier", ""),
                "invoice_number": inv.get("invoice_number", ""),
                "total": inv.get("total"),
                "flags": flags,
                "decision": decision,
                "reviewer_note": note,
                "status": status,
            }
        )

    if new_xero_rows:
        write_header = not xero_path.exists() or xero_path.stat().st_size == 0
        with xero_path.open("a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=XERO_FIELDNAMES)
            if write_header:
                w.writeheader()
            w.writerows(new_xero_rows)

    if audit_entries:
        with log_path.open("a", encoding="utf-8") as f:
            for entry in audit_entries:
                f.write(json.dumps(entry) + "\n")

    return counts


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--extractor", default="bedrock")
    a = ap.parse_args()
    c = apply_decisions(a.extractor)
    print(
        f"{c['exported']} approved and exported, {c['already_exported']} already exported (skipped), "
        f"{c['blocked_missing_note']} blocked (missing bank-change note), "
        f"{c['rejected']} rejected, {c['pending']} still waiting"
    )


if __name__ == "__main__":
    main()
