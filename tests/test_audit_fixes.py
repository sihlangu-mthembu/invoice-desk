"""Frauds and slips that got through until an audit on 26 December 2026."""

import csv
import datetime as dt
import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from apply_decisions import apply_decisions, verify_log
from invoice_desk.checks import APIndex, check, says_bank_changed

V = [{"vendor_id": "V1", "name": "Karoo Paper (Pty) Ltd", "vat_number": "4123456789", "account_number": "111", 
      "payment_terms_days": 30}]
P = [{"po_number": "PO-1", "vendor_id": "V1", "description": "Paper", "unit_price": "100"}]
G = [{"po_number": "PO-1", "description": "Paper", "quantity_received": "100"}]
INV = {"supplier": "Karoo Paper (Pty) Ltd", "vat_number": "4123456789", "invoice_number": "INV-1001", "invoice_date": "2026-11-02",
       "po_number": "PO-1", "lines": [{"description": "Paper", "quantity": 10.0, "unit_price": 100.0}],
       "subtotal": 1000.0, "vat": 150.0, "total": 1150.0, "bank": "FNB", "account_number": "111"}


def flags(inv, vendors=V, earlier=(), today=None):
    """Both ways of asking must agree: with the index, and without it."""
    ix, seen = APIndex(vendors, P, G), []
    for e in earlier:
        ix.record(e)
        seen.append({"supplier_key": "karoo paper", **{k: e[k] for k in ("invoice_number", "invoice_date", "total", "po_number", "lines")}})
    a = check(inv, vendors, P, G, [], [], index=ix, today=today)
    assert a == check(inv, vendors, P, G, seen, [], today=today)
    return a


class Checks(unittest.TestCase):
    def test_a_clean_invoice_is_clean(self):
        self.assertEqual(flags(INV, today=dt.date(2026, 12, 26)), [])

    def test_a_shadow_supplier(self):
        same_name = dict(V[0], vendor_id="V9", name="Karoo Paper CC", account_number="999")
        same_bank = dict(V[0], vendor_id="V9", name="Umoya Trading")
        for extra in (same_name, same_bank):
            for order in ([V[0], extra], [extra, V[0]]):
                self.assertIn("VENDOR_MASTER_CLASH", flags(INV, order))

    def test_the_same_bill_twice_under_another_number(self):
        self.assertIn("POSSIBLE_DUPLICATE", flags(dict(INV, invoice_number="INV-2002"), earlier=[INV]))
        for number in ("INV-1OO1", "lNV 1001", "inv/1001"):
            self.assertIn("DUPLICATE", flags(dict(INV, invoice_number=number), earlier=[INV]))
        self.assertNotIn("POSSIBLE_DUPLICATE", flags(dict(INV, invoice_number="INV-2002", invoice_date="2026-12-02"), earlier=[INV]))

    def test_amounts_that_are_not_numbers(self):
        nan = float("nan")
        bad = dict(INV, subtotal=nan, vat=nan, total=nan, lines=[{"description": "Paper", "quantity": nan, "unit_price": 100.0}])
        self.assertIn("INVALID_LINE_OR_AMOUNT", flags(bad))

    def test_dated_in_the_future(self):
        self.assertIn("INVALID_DATE", flags(dict(INV, invoice_date="2031-01-01"), today=dt.date(2026, 12, 26)))

    def test_the_invoice_announces_new_banking_details(self):
        for t in ("Please note our new banking details", "Our bank account has been changed", "NB: updated bank details below"):
            self.assertTrue(says_bank_changed(t), t)
        for t in ("Banking details: FNB, account 62845511023", "New chairs for the bank", "Payment into our account within 30 days"):
            self.assertFalse(says_bank_changed(t), t)


class Decisions(unittest.TestCase):
    def run_one(self, sheet=None, issues=("BANK_DETAILS_CHANGED",), extracted=None, times=1):
        d = pathlib.Path(tempfile.mkdtemp())
        with (d / "vendors.csv").open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(V[0]))
            w.writeheader()
            w.writerows(V)
        (d / "results_rules.json").write_text(json.dumps({"results": [{"file": "a.pdf", "issues": list(issues), "extracted": dict(INV, **(extracted or {}))}]}))
        row = {"file": "a.pdf", "supplier": INV["supplier"], "invoice_number": INV["invoice_number"], "total": INV["total"],
               "flags": "; ".join(issues), "decision": "APPROVE", "reviewer_note": "", **(sheet or {})}
        with (d / "exceptions_rules.csv").open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(row))
            w.writeheader()
            w.writerow(row)
        for _ in range(times):
            c = apply_decisions("rules", out_dir=d, data_dir=d, by="tester")
        return {k: v for k, v in c.items() if v}, d

    def test_deleting_the_flag_from_the_sheet_changes_nothing(self):
        self.assertEqual(self.run_one({"flags": ""})[0], {"blocked_missing_note": 1})

    def test_every_critical_flag_needs_a_note(self):
        for flag in ("DUPLICATE", "UNKNOWN_SUPPLIER", "VENDOR_MASTER_CLASH"):
            self.assertEqual(self.run_one(issues=(flag,))[0], {"blocked_missing_note": 1})
        self.assertEqual(self.run_one({"reviewer_note": "phoned them"})[0], {"exported": 1})

    def test_the_invoice_changed_after_it_was_reviewed(self):
        self.assertEqual(self.run_one({"reviewer_note": "phoned them"}, extracted={"total": 9e6})[0], {"blocked_changed_since_review": 1})

    def test_one_that_cannot_be_exported_does_not_stop_the_run(self):
        self.assertEqual(self.run_one({"reviewer_note": "phoned them"}, extracted={"invoice_date": ""})[0], {"blocked_cannot_export": 1})

    def test_a_decision_about_an_unknown_file_is_counted(self):
        self.assertEqual(self.run_one({"file": "b.pdf"})[0], {"unknown_file": 1})

    def test_the_log_names_who_decided_and_shows_changes(self):
        _, d = self.run_one({"reviewer_note": "phoned them"}, times=3)
        log = d / "decisions_log_rules.jsonl"
        rows = [json.loads(x) for x in log.read_text().splitlines()]
        self.assertEqual([r["decided_by"] for r in rows], ["tester"] * 3)
        head = f"3:{rows[2]['entry_hash'][:16]}"
        self.assertEqual(verify_log(log, head), [])
        lines = log.read_text().splitlines()
        log.write_text("\n".join(lines[:2]) + "\n")
        self.assertIn("is gone", verify_log(log, head)[0])
        log.write_text("\n".join([lines[0].replace("phoned them", "no idea"), *lines[1:]]) + "\n")
        self.assertIn("line 1 was changed", verify_log(log)[0])


if __name__ == "__main__":
    unittest.main()
