"""After a reviewer has marked out/exceptions_<extractor>.csv (decision = APPROVE or REJECT),
append the approved invoices to the Xero import file and log every decision.

Usage:  python apply_decisions.py --extractor bedrock
"""
import argparse
import csv
import json
import pathlib

from run import OUT, read, xero_rows
from invoice_desk.checks import _key

ap = argparse.ArgumentParser()
ap.add_argument("--extractor", default="bedrock")
a = ap.parse_args()
results = {r["file"]: r for r in json.loads((OUT / f"results_{a.extractor}.json").read_text())["results"]}
vendors = read("vendors.csv")
decisions = list(csv.DictReader(open(OUT / f"exceptions_{a.extractor}.csv", encoding="utf-8")))
approved = [d for d in decisions if d["decision"].strip().upper() == "APPROVE"]
pending = [d for d in decisions if d["decision"].strip().upper() not in ("APPROVE", "REJECT")]
rows = []
for d in approved:
    inv = results[d["file"]]["extracted"]
    terms = next((v["payment_terms_days"] for v in vendors if _key(v["name"]) == _key(inv["supplier"])), 30)
    rows += xero_rows(inv, terms)
path = OUT / f"xero_bills_import_{a.extractor}.csv"
with open(path, "a", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["*ContactName"])
    if path.stat().st_size == 0:
        w.writeheader()
    w.writerows(rows)
print(f"{len(approved)} approved and exported, {len(decisions) - len(approved) - len(pending)} rejected, {len(pending)} still waiting")
