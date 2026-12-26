"""After a reviewer has marked out/exceptions_<extractor>.csv (decision = APPROVE or REJECT),
append the approved invoices to the Xero import file idempotently and log every decision.

Safeguards:
- Supports Excel UTF-8 BOM and semicolon-delimited CSVs.
- Idempotent: never re-exports an invoice already present in the Xero file or decision log.
- Fraud guard: approving anything CRITICAL (changed bank details, unknown supplier, duplicate, clash in the vendor master) needs a
  reviewer_note. The flags are taken from the results, never from the sheet: a reviewer can edit the sheet.
- A decision counts only for the invoice that was reviewed: supplier, number and total must still be the same.
- One bad row is reported and never stops the others.
- Audit log: appends every processed decision, and who made it, to out/decisions_log_<extractor>.jsonl. Each line holds the hash of
  the one before; --verify-log checks them, with --head to catch lines cut off (invoice_desk/auditseal.py).

Usage:  python apply_decisions.py --extractor bedrock
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import getpass
import hashlib
import io
import json
import pathlib

from invoice_desk import auditseal
from invoice_desk.checks import CRITICAL_FLAGS, _inv_num_key, _key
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


def _hash(entry: dict) -> str:
    return hashlib.sha256(json.dumps({k: v for k, v in entry.items() if k != "entry_hash"}, sort_keys=True).encode()).hexdigest()


def verify_log(path: pathlib.Path, head: str | None = None) -> list[str]:
    if not path.exists():
        return [f"{path} doesn't exist"]
    out, before = [], "0" * 64
    for n, line in enumerate(x for x in path.read_text(encoding="utf-8").splitlines() if x.strip()):
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            return [f"line {n + 1} can't be read"]
        if e.get("seq") != n + 1 or e.get("prev_hash") != before or e.get("entry_hash") != _hash(e):
            out.append(f"line {n + 1} was changed, added or moved, or a line before it was removed")
            break
        before = e["entry_hash"]
    return out + auditseal.problems(path, head)


def _same_invoice(sheet: dict, inv: dict) -> bool:
    def total(x):
        try:
            return round(float(str(x).replace(" ", "").replace(",", ".") if isinstance(x, str) else x), 2)
        except (TypeError, ValueError):
            return None
    return (_key(sheet.get("supplier", "").lstrip("'")) == _key(inv.get("supplier", ""))
            and _inv_num_key(sheet.get("invoice_number", "").lstrip("'")) == _inv_num_key(inv.get("invoice_number", ""))
            and total(sheet.get("total")) == total(inv.get("total")))


def apply_decisions(
    extractor: str = "bedrock",
    *,
    out_dir: pathlib.Path = OUT,
    data_dir: pathlib.Path | None = None,
    by: str = "",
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
    counts = {"exported": 0, "already_exported": 0, "rejected": 0, "blocked_missing_note": 0, "pending": 0,
              "blocked_changed_since_review": 0, "blocked_cannot_export": 0, "rejected_too_late": 0, "unknown_file": 0}
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")

    for d in decisions:
        decision = d.get("decision", "").strip().upper()
        fname = d.get("file", "").lstrip("'")
        note = d.get("reviewer_note", "").strip()

        if decision not in ("APPROVE", "REJECT"):
            counts["pending"] += 1
            continue

        rec_row = results.get(fname)
        if rec_row is None:
            counts["unknown_file"] += 1
            continue
        inv = rec_row["extracted"]
        # The sheet may add a flag, never take one away.
        issues = set(rec_row.get("issues") or []) | {x.strip() for x in d.get("flags", "").split(";") if x.strip()}
        flags = "; ".join(sorted(issues))
        sup_key = _key(inv.get("supplier", ""))
        inv_key = _inv_num_key(inv.get("invoice_number", ""))

        if decision == "REJECT":
            status = "rejected_too_late" if sup_key and inv_key and (sup_key, inv_key) in exported_keys and "DUPLICATE" not in issues else "rejected"
            counts[status] += 1
        elif not _same_invoice(d, inv):
            status = "blocked_changed_since_review"
            counts[status] += 1
        elif CRITICAL_FLAGS & issues and len(note) < 5:
            counts["blocked_missing_note"] += 1
            status = "blocked_missing_note"
        elif sup_key and inv_key and (sup_key, inv_key) in exported_keys:
            counts["already_exported"] += 1
            status = "already_exported"
        else:
            try:
                new_xero_rows += xero_rows(inv, vendor_terms.get(sup_key, 30))
                status = "exported"
            except (ValueError, TypeError, KeyError):  # no real date, no lines: fix the invoice, not the decision
                status = "blocked_cannot_export"
            if status == "exported" and sup_key and inv_key:
                exported_keys.add((sup_key, inv_key))
            counts[status] += 1

        audit_entries.append(
            {
                "timestamp_utc": now,
                "decided_by": by or getpass.getuser(),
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
        old = [json.loads(x) for x in log_path.read_text(encoding="utf-8").splitlines() if x.strip()] if log_path.exists() else []
        before, seq = (old[-1].get("entry_hash", "0" * 64), len(old)) if old else ("0" * 64, 0)
        for entry in audit_entries:
            seq += 1
            entry.update(seq=seq, prev_hash=before)
            before = entry["entry_hash"] = _hash(entry)
            with log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
            auditseal.seal(log_path, entry)

    return counts


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--extractor", default="bedrock")
    ap.add_argument("--by", default="", help="who made the decisions (default: the user signed in to this computer)")
    ap.add_argument("--verify-log", action="store_true", help="check that the log of decisions is whole, and stop")
    ap.add_argument("--head", help="with --verify-log: the head kept from an earlier run, such as 12:3f9c0a1b2c3d4e5f")
    a = ap.parse_args()
    if a.verify_log:
        bad = verify_log(OUT / f"decisions_log_{a.extractor}.jsonl", a.head)
        print("\n".join(["LOG NOT WHOLE", *bad]) if bad else "The log of decisions is whole.")
        raise SystemExit(2 if bad else 0)
    c = apply_decisions(a.extractor, by=a.by)
    print(
        f"{c['exported']} approved and exported, {c['already_exported']} already exported (skipped), "
        f"{c['blocked_missing_note']} blocked (a critical flag needs a note), "
        f"{c['rejected']} rejected, {c['pending']} still waiting"
        + "".join(f"\n{c[k]} {say}" for k, say in (
            ("blocked_changed_since_review", "NOT exported: the invoice isn't the one that was reviewed any more"),
            ("blocked_cannot_export", "NOT exported: no real date, or unreadable amounts"),
            ("rejected_too_late", "rejected AFTER being exported: stop these in Xero"),
            ("unknown_file", "decision(s) for a file that isn't in the results")) if c[k])
    )


if __name__ == "__main__":
    main()
