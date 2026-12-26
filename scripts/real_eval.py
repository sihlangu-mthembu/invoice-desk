"""Large-scale SA accounts-payable adversarial & throughput benchmark for invoice-desk.

Evaluates build (seed=202601) or held (seed=202699) 2,000-invoice AP month-end ledgers
against 150 vendors, 2,500 PO lines, and 2,500 GRN lines, plus baseline 743add1 comparison.

Usage:
    python scripts/real_eval.py build
    python scripts/real_eval.py held --baseline-repo <path-to-743add1-worktree>
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import pathlib
import random
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SEEDS = {"build": 202601, "held": 202699}

ITEMS = [
    ("Laser Toner Cartridge", 1150.0),
    ("Cloud Compute Nodes", 4800.0),
    ("Fibre Connectivity Link", 3250.0),
    ("Actuarial Audit Hours", 2100.0),
    ("Courier Parcel Batch", 640.0),
    ("Data Centre Rack Unit", 7900.0),
    ("Managed Security Seat", 390.0),
    ("Office Stationery Pack", 520.0),
]


def build_ap_ledger(seed: int) -> tuple[list[dict], list[dict], list[dict], list[tuple[dict, set[str]]]]:
    rng = random.Random(seed)
    prefix = "B" if seed == SEEDS["build"] else "H"
    vendors = []
    for i in range(1, 151):
        vendors.append(
            {
                "vendor_id": f"{prefix}V{i:03d}",
                "name": f"Karoo {prefix} Supplier {i:03d} (Pty) Ltd",
                "vat_number": f"4{rng.randint(100000000, 999999999)}",
                "account_number": f"62{rng.randint(100000000, 999999999)}",
                "payment_terms_days": str(rng.choice([30, 45, 60])),
            }
        )

    pos, grns = [], []
    po_lookup: dict[int, tuple[dict, str, str, int, float]] = {}
    for p_idx in range(1, 2501):
        v = vendors[(p_idx - 1) % len(vendors)]
        po_num = f"{prefix}PO-{p_idx:05d}"
        desc, base_price = ITEMS[p_idx % len(ITEMS)]
        unit_price = round(base_price * rng.uniform(0.85, 1.15), 2)
        qty = rng.randint(5, 25)
        pos.append(
            {
                "po_number": po_num,
                "vendor_id": v["vendor_id"],
                "description": desc,
                "quantity": str(qty),
                "unit_price": f"{unit_price:.2f}",
            }
        )
        grns.append({"po_number": po_num, "description": desc, "quantity_received": str(qty)})
        po_lookup[p_idx] = (v, po_num, desc, qty, unit_price)

    invoices: list[tuple[dict, set[str]]] = []
    base_date = dt.date(2026, 10, 1)

    def make_clean(idx: int, po_idx: int, qty_override: int | None = None) -> dict:
        v, po_num, desc, qty, unit_price = po_lookup[po_idx]
        q = qty_override if qty_override is not None else qty
        sub = round(q * unit_price, 2)
        vat = round(sub * 0.15, 2)
        tot = round(sub + vat, 2)
        return {
            "supplier": v["name"],
            "vat_number": v["vat_number"],
            "invoice_number": f"{prefix}INV-{idx:05d}",
            "invoice_date": (base_date + dt.timedelta(days=idx % 60)).isoformat(),
            "po_number": po_num,
            "lines": [{"description": desc, "quantity": q, "unit_price": unit_price}],
            "subtotal": sub,
            "vat": vat,
            "total": tot,
            "account_number": v["account_number"],
        }

    # 1,500 clean invoices (indices 1..1500)
    for i in range(1, 1501):
        invoices.append((make_clean(i, i), set()))

    # 500 planted fraud & defect invoices across 12 classes (indices 1501..2000)
    idx = 1501
    po_cursor = 1501

    # 1) 40 pairs = 80 invoices for split-invoice cumulative PO over-billing
    #    First invoice of pair is clean (60% of received qty); second invoice pushes total to 120% -> QTY_NOT_RECEIVED
    for _ in range(40):
        _, _, _, rec_qty, _ = po_lookup[po_cursor]
        q1 = max(2, int(rec_qty * 0.6))
        q2 = max(2, rec_qty - q1 + 2)
        invoices.append((make_clean(idx, po_cursor, qty_override=q1), set()))
        idx += 1
        invoices.append((make_clean(idx, po_cursor, qty_override=q2), {"QTY_NOT_RECEIVED"}))
        idx += 1
        po_cursor += 1

    # 2) 40 unordered phantom line items on valid PO
    for _ in range(40):
        inv = make_clean(idx, po_cursor)
        inv["lines"][0]["description"] = "Unordered Luxury Monitor"
        invoices.append((inv, {"LINE_NOT_ON_PO", "QTY_NOT_RECEIVED"}))
        idx += 1
        po_cursor += 1

    # 3) 40 empty / negative line invoices
    for j in range(40):
        inv = make_clean(idx, po_cursor)
        if j % 2 == 0:
            inv["lines"], inv["subtotal"], inv["vat"], inv["total"] = [], 0.0, 0.0, 0.0
            invoices.append((inv, {"INVALID_LINE_OR_AMOUNT"}))
        else:
            inv["lines"][0]["quantity"] = -2
            inv["subtotal"] = round(-2 * inv["lines"][0]["unit_price"], 2)
            inv["vat"] = round(inv["subtotal"] * 0.15, 2)
            inv["total"] = round(inv["subtotal"] + inv["vat"], 2)
            invoices.append((inv, {"INVALID_LINE_OR_AMOUNT"}))
        idx += 1
        po_cursor += 1

    # 4) 40 case/whitespace/punctuation variant duplicates of earlier clean invoices
    for j in range(40):
        orig = invoices[j][0]
        dup = dict(orig)
        dup["lines"] = [dict(line) for line in orig["lines"]]
        raw = orig["invoice_number"]
        dup["invoice_number"] = raw.lower().replace("-", " ") if j % 2 == 0 else f" {raw.replace('-', '/')} "
        invoices.append((dup, {"DUPLICATE"}))
        idx += 1

    # 5) 40 invalid invoice dates
    for _ in range(40):
        inv = make_clean(idx, po_cursor)
        inv["invoice_date"] = "2026-02-30"
        invoices.append((inv, {"INVALID_DATE"}))
        idx += 1
        po_cursor += 1

    # 6) 40 BEC bank-account fraud
    for _ in range(40):
        inv = make_clean(idx, po_cursor)
        inv["account_number"] = "62999999999"
        invoices.append((inv, {"BANK_DETAILS_CHANGED"}))
        idx += 1
        po_cursor += 1

    # 7) 40 price above PO (> 2%)
    for _ in range(40):
        inv = make_clean(idx, po_cursor)
        inv["lines"][0]["unit_price"] = round(inv["lines"][0]["unit_price"] * 1.12, 2)
        inv["subtotal"] = round(inv["lines"][0]["quantity"] * inv["lines"][0]["unit_price"], 2)
        inv["vat"] = round(inv["subtotal"] * 0.15, 2)
        inv["total"] = round(inv["subtotal"] + inv["vat"], 2)
        invoices.append((inv, {"PRICE_ABOVE_PO"}))
        idx += 1
        po_cursor += 1

    # 8) 40 VAT math errors
    for _ in range(40):
        inv = make_clean(idx, po_cursor)
        inv["vat"] = round(inv["subtotal"] * 0.14, 2)
        inv["total"] = round(inv["subtotal"] + inv["vat"], 2)
        invoices.append((inv, {"VAT_MATH"}))
        idx += 1
        po_cursor += 1

    # 9) 40 total math errors
    for _ in range(40):
        inv = make_clean(idx, po_cursor)
        inv["total"] = round(inv["total"] + 150.0, 2)
        invoices.append((inv, {"TOTAL_MATH"}))
        idx += 1
        po_cursor += 1

    # 10) 40 invalid VAT numbers
    for _ in range(40):
        inv = make_clean(idx, po_cursor)
        inv["vat_number"] = "312345678"
        invoices.append((inv, {"INVALID_VAT_NUMBER"}))
        idx += 1
        po_cursor += 1

    # 11) 40 missing / unknown PO
    for _ in range(40):
        inv = make_clean(idx, po_cursor)
        inv["po_number"] = "PO-99999"
        invoices.append((inv, {"NO_PO"}))
        idx += 1
        po_cursor += 1

    # 12) 20 unknown suppliers
    for _ in range(20):
        inv = make_clean(idx, po_cursor)
        inv["supplier"] = f"Ghost Vendor {idx} (Pty) Ltd"
        invoices.append((inv, {"UNKNOWN_SUPPLIER"}))
        idx += 1
        po_cursor += 1

    assert len(invoices) == 2000, f"Expected 2000 invoices, got {len(invoices)}"
    return vendors, pos, grns, invoices


def run_ledger_check(split: str, baseline_repo: pathlib.Path | None = None) -> dict:
    from apply_decisions import apply_decisions
    from invoice_desk.checks import APIndex, check, safe_csv_cell
    from invoice_desk.extract import verify_grounding
    from run import xero_rows

    vendors, pos, grns, ledger = build_ap_ledger(SEEDS[split])

    t0 = time.perf_counter()
    index = APIndex(vendors, pos, grns)
    clean_total = clean_false_alarms = 0
    planted_total = planted_caught = 0
    missed_by_type: dict[str, int] = {}
    for inv, expected in ledger:
        issues = check(inv, vendors, pos, grns, [], [], index=index)
        index.record(inv, is_duplicate="DUPLICATE" in issues)
        if not expected:
            clean_total += 1
            if issues:
                clean_false_alarms += 1
        else:
            planted_total += 1
            if expected <= set(issues):
                planted_caught += 1
            else:
                for miss in expected - set(issues):
                    missed_by_type[miss] = missed_by_type.get(miss, 0) + 1
    upgraded_s = time.perf_counter() - t0

    # M2: Grounding spoof tests + 50-PDF shipped suite
    spoof_text = "INVOICE 26-00100 VAT 4123456789 account 62011223344 PO-100 Net R 200.00 VAT R 30.00 Total R 230.00"
    spoof_inv = {
        "vat_number": "4123456789",
        "account_number": "1122",
        "invoice_number": "",
        "po_number": "PO-100",
        "subtotal": 200.0,
        "vat": 30.0,
        "total": 130.0,
    }
    spoof_caught = {"account_number", "invoice_number", "total"} <= set(verify_grounding(spoof_inv, spoof_text))

    # Run shipped 50-PDF pipeline into memory/existing out via subprocess
    subprocess.check_call([sys.executable, str(ROOT / "run.py"), "--extractor", "rules"], stdout=subprocess.DEVNULL)
    eval_out = subprocess.check_output([sys.executable, str(ROOT / "evaluate.py"), "--extractor", "rules"], text=True)
    eval_md = (ROOT / "out" / "evaluation_rules.md").read_text(encoding="utf-8")
    pdf_50_ok = (
        "**28 of 28 problem invoices** were stopped for review; **0 slipped through**" in eval_md
        and "**0 of 22 clean invoices** were sent for review unnecessarily" in eval_md
        and eval_md.count("| 50/50 |") == 10
    )

    # M3: apply_decisions idempotency, BEC guard, BOM+semicolon, priority, OWASP formula neutralization
    with tempfile.TemporaryDirectory() as td:
        tdp = pathlib.Path(td)
        dd, od = tdp / "data", tdp / "out"
        dd.mkdir()
        od.mkdir()
        with (dd / "vendors.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(vendors[0]))
            w.writeheader()
            w.writerows(vendors)
        inv_a = dict(ledger[0][0])
        inv_a["supplier"] = "\t=HYPERLINK(\"http://evil\")"
        inv_b = dict(ledger[1][0])
        (od / "results_rules.json").write_text(
            json.dumps({"meta": {"extractor": "rules"}, "results": [{"file": "A.pdf", "extracted": inv_a}, {"file": "B.pdf", "extracted": inv_b}]}),
            encoding="utf-8",
        )
        (od / "exceptions_rules.csv").write_bytes(
            (
                "\ufeffpriority;file;supplier;invoice_number;total;flags;why;decision;reviewer_note\n"
                f"HIGH;A.pdf;{inv_a['supplier']};{inv_a['invoice_number']};{inv_a['total']};PRICE_ABOVE_PO;Price;APPROVE;Checked\n"
                f"CRITICAL;B.pdf;{inv_b['supplier']};{inv_b['invoice_number']};{inv_b['total']};BANK_DETAILS_CHANGED;Fraud;APPROVE;\n"
            ).encode()
        )
        r1 = apply_decisions("rules", out_dir=od, data_dir=dd)
        r2 = apply_decisions("rules", out_dir=od, data_dir=dd)
        xero_txt = (od / "xero_bills_import_rules.csv").read_text(encoding="utf-8")
        log_lines = (od / "decisions_log_rules.jsonl").read_text(encoding="utf-8").splitlines()
        m3_ok = (
            r1["exported"] == 1
            and r1["blocked_missing_note"] == 1
            and r2["exported"] == 0
            and r2["already_exported"] == 1
            and len(xero_txt.splitlines()) == 2
            and "'\t=HYPERLINK" in xero_txt
            and len(log_lines) == 4
            and safe_csv_cell("  =CMD").startswith("'")
            and len(xero_rows(ledger[0][0], 30)) == 1
        )

    out = {
        "split": split,
        "invoices": len(ledger),
        "vendors": len(vendors),
        "po_lines": len(pos),
        "grn_lines": len(grns),
        "upgraded_seconds": round(upgraded_s, 4),
        "m1_detection": {
            "clean_total": clean_total,
            "clean_false_alarms": clean_false_alarms,
            "planted_total": planted_total,
            "planted_caught": planted_caught,
            "missed_by_type": missed_by_type,
            "pass": clean_false_alarms == 0 and planted_caught == planted_total,
        },
        "m2_grounding_and_50pdf": {
            "spoof_caught": spoof_caught,
            "pdf_50_ok": pdf_50_ok,
            "eval_preview": eval_out.splitlines()[:8],
            "pass": spoof_caught and pdf_50_ok,
        },
        "m3_decisions_and_security": {
            "pass": m3_ok,
        },
    }

    if baseline_repo is not None:
        # Run baseline check() in a clean subprocess pointing sys.path at baseline_repo
        runner = f"""
import json, pathlib, sys, time
sys.path.insert(0, {str(baseline_repo)!r})
from invoice_desk.checks import _key, check
sys.path.insert(1, {str(ROOT)!r})
from scripts.real_eval import build_ap_ledger, SEEDS
vendors, pos, grns, ledger = build_ap_ledger(SEEDS[{split!r}])
t0 = time.perf_counter()
seen = []
planted_total = planted_caught = clean_fa = 0
missed = {{}}
for inv, expected in ledger:
    issues = check(inv, vendors, pos, grns, seen, [])
    seen.append({{"supplier_key": _key(inv["supplier"]), "invoice_number": inv["invoice_number"]}})
    if not expected:
        if issues: clean_fa += 1
    else:
        planted_total += 1
        if expected <= set(issues):
            planted_caught += 1
        else:
            for m in expected - set(issues):
                missed[m] = missed.get(m, 0) + 1
elapsed = time.perf_counter() - t0
print(json.dumps({{"elapsed_s": round(elapsed, 4), "planted_caught": planted_caught, "planted_total": planted_total, "clean_false_alarms": clean_fa, "missed_by_type": missed}}))
"""
        base_out = subprocess.check_output([sys.executable, "-c", runner], text=True)
        base = json.loads(base_out)
        base["speedup_x"] = round(base["elapsed_s"] / upgraded_s, 2)
        out["baseline_743add1"] = base

    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("split", choices=sorted(SEEDS))
    ap.add_argument("--baseline-repo", type=pathlib.Path, default=None)
    args = ap.parse_args()
    print(json.dumps(run_ledger_check(args.split, baseline_repo=args.baseline_repo), indent=2))


if __name__ == "__main__":
    main()
