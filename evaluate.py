"""Score a run against the answer key in data/labels.json.

- Error catching: for each planted issue type, how many invoices were flagged with it (recall),
  and how many flags were raised where nothing was planted (false alarms).
- Extraction accuracy: share of invoices where each field matches the true value.
Usage:  python evaluate.py --extractor bedrock      -> out/evaluation_<extractor>.md
"""
import argparse
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent
OUT = ROOT / "out"
ap = argparse.ArgumentParser()
ap.add_argument("--extractor", default="bedrock")
a = ap.parse_args()
run = json.loads((OUT / f"results_{a.extractor}.json").read_text())
labels = {l["file"]: l for l in json.loads((ROOT / "data" / "labels.json").read_text())}
res = {r["file"]: r for r in run["results"]}

types = sorted({i for l in labels.values() for i in l["issues"]})
lines = [
    f"# Invoice Desk evaluation: {a.extractor} extractor",
    "",
    (
        f"Model: {run['meta'].get('model') or 'n/a (rules)'} · {run['meta']['invoices']} invoices · "
        f"{run['meta']['seconds_total']} s in total · run {run['meta']['run_at']}"
    ),
    "",
]

# invoice-level routing: should it have gone to a person?
should = {f for f, l in labels.items() if l["issues"]}
did = {f for f, r in res.items() if r["issues"]}
caught, missed, false_alarm = should & did, should - did, did - should
lines += ["## Routing (the decision that matters)", "",
          f"- **{len(caught)} of {len(should)} problem invoices** were stopped for review; **{len(missed)} slipped through**.",
          f"- **{len(false_alarm)} of {len(labels) - len(should)} clean invoices** were sent for review unnecessarily.",
          f"- {len(labels) - len(should) - len(false_alarm)} clean invoices went straight to the Xero import file.", ""]
if missed:
    lines.append("Slipped through: " + ", ".join(f"{f} ({', '.join(labels[f]['issues'])})" for f in sorted(missed)) + "\n")

lines += ["## By planted issue", "", "| Issue | Planted | Flagged with the right reason |", "| --- | --- | --- |"]
for t in types:
    files = [f for f, l in labels.items() if t in l["issues"]]
    hit = sum(1 for f in files if t in res[f]["issues"])
    lines.append(f"| {t} | {len(files)} | {hit} |")
extra = {}
for f, r in res.items():
    for i in r["issues"]:
        if i not in labels[f]["issues"]:
            extra.setdefault(i, []).append(f)
lines += ["", "Other flags raised (not the planted issue): " + ("none" if not extra else
          "; ".join(f"{i}: {', '.join(sorted(fs))}" for i, fs in sorted(extra.items()))), ""]

fields = ["supplier", "vat_number", "invoice_number", "invoice_date", "po_number", "subtotal", "vat", "total", "account_number", "lines"]
def same(k, got, true):
    if k == "lines":
        return [(l["description"], float(l["quantity"]), round(float(l["unit_price"]), 2)) for l in got or []] == \
               [(l["description"], float(l["quantity"]), round(float(l["unit_price"]), 2)) for l in true]
    if k in ("subtotal", "vat", "total"):
        return got is not None and abs(float(got) - float(true)) < 0.005
    if k == "supplier":  # one layout prints the name in capitals: copying it as printed is correct
        return str(got or "").strip().lower() == str(true or "").strip().lower()
    return str(got or "").strip() == str(true or "").strip()
lines += ["## Extraction accuracy", "", "| Field | Correct |", "| --- | --- |"]
for k in fields:
    ok = sum(1 for f, r in res.items() if r["extracted"] and same(k, r["extracted"].get(k), labels[f]["true"][k]))
    lines.append(f"| {k} | {ok}/{len(res)} |")
(OUT / f"evaluation_{a.extractor}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
print("\n".join(lines[:12]))
