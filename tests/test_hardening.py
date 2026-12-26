"""Production hardening, fraud-detection, grounding, idempotency, and security tests."""

from __future__ import annotations

import csv
import json
import pathlib
import tempfile
import unittest

from apply_decisions import apply_decisions
from invoice_desk.checks import APIndex, check, priority_for, safe_csv_cell
from invoice_desk.extract import rules_extract, verify_grounding
from run import xero_rows

VENDORS = [
    {
        "vendor_id": "V1",
        "name": "Karoo Office Supplies (Pty) Ltd",
        "vat_number": "4123456789",
        "account_number": "62011223344",
        "payment_terms_days": "30",
    }
]
POS = [
    {"po_number": "PO-100", "vendor_id": "V1", "description": "Toner Cartridge", "quantity": "10", "unit_price": "100.00"}
]
GRNS = [{"po_number": "PO-100", "description": "Toner Cartridge", "quantity_received": "10"}]


def _inv(**kw) -> dict:
    d = {
        "supplier": "Karoo Office Supplies (Pty) Ltd",
        "vat_number": "4123456789",
        "invoice_number": "26-00100",
        "invoice_date": "2026-11-15",
        "po_number": "PO-100",
        "lines": [{"description": "Toner Cartridge", "quantity": 4, "unit_price": 100.0}],
        "subtotal": 400.0,
        "vat": 60.0,
        "total": 460.0,
        "account_number": "62011223344",
    }
    d.update(kw)
    return d


class ProductionHardeningTests(unittest.TestCase):
    def test_split_invoice_cumulative_po_overbilling_caught(self):
        idx = APIndex(VENDORS, POS, GRNS)
        inv1 = _inv(invoice_number="26-00101", lines=[{"description": "Toner Cartridge", "quantity": 6, "unit_price": 100.0}], subtotal=600.0, vat=90.0, total=690.0)
        inv2 = _inv(invoice_number="26-00102", lines=[{"description": "Toner Cartridge", "quantity": 6, "unit_price": 100.0}], subtotal=600.0, vat=90.0, total=690.0)
        self.assertEqual(check(inv1, VENDORS, POS, GRNS, [], [], index=idx), [])
        idx.record(inv1)
        issues2 = check(inv2, VENDORS, POS, GRNS, [], [], index=idx)
        self.assertIn("QTY_NOT_RECEIVED", issues2)

        # Also works without APIndex when seen records po_number + lines
        seen = [{"supplier_key": "karoo office supplies", "invoice_number": "26-00101", "po_number": "PO-100", "lines": inv1["lines"]}]
        self.assertIn("QTY_NOT_RECEIVED", check(inv2, VENDORS, POS, GRNS, seen, []))

    def test_unordered_phantom_line_item_caught(self):
        bad = _inv(
            lines=[{"description": "Executive Espresso Machine", "quantity": 1, "unit_price": 400.0}],
            subtotal=400.0,
            vat=60.0,
            total=460.0,
        )
        issues = check(bad, VENDORS, POS, GRNS, [], [])
        self.assertIn("LINE_NOT_ON_PO", issues)
        self.assertIn("QTY_NOT_RECEIVED", issues)

    def test_empty_lines_and_negative_amounts_caught(self):
        empty = _inv(lines=[], subtotal=0.0, vat=0.0, total=0.0)
        self.assertIn("INVALID_LINE_OR_AMOUNT", check(empty, VENDORS, POS, GRNS, [], []))
        neg = _inv(
            lines=[
                {"description": "Toner Cartridge", "quantity": 6, "unit_price": 100.0},
                {"description": "Toner Cartridge", "quantity": -2, "unit_price": 100.0},
            ],
            subtotal=400.0,
            vat=60.0,
            total=460.0,
        )
        self.assertIn("INVALID_LINE_OR_AMOUNT", check(neg, VENDORS, POS, GRNS, [], []))

    def test_duplicate_invoice_case_whitespace_and_punctuation_variants(self):
        idx = APIndex(VENDORS, POS, GRNS)
        first = _inv(invoice_number="INV-0042")
        self.assertEqual(check(first, VENDORS, POS, GRNS, [], [], index=idx), [])
        idx.record(first)
        for variant in ("inv-0042", "INV 0042", " inv/0042 ", "INV_0042"):
            with self.subTest(variant=variant):
                self.assertIn("DUPLICATE", check(_inv(invoice_number=variant), VENDORS, POS, GRNS, [], [], index=idx))

    def test_invalid_date_and_missing_invoice_number_flagged(self):
        self.assertIn("INVALID_DATE", check(_inv(invoice_date="2026-02-30"), VENDORS, POS, GRNS, [], []))
        self.assertIn("INVALID_DATE", check(_inv(invoice_date=None), VENDORS, POS, GRNS, [], []))
        self.assertIn("MISSING_INVOICE_NUMBER", check(_inv(invoice_number="   "), VENDORS, POS, GRNS, [], []))

    def test_verify_grounding_blocks_substring_coincidence_and_missing_fields(self):
        text = "INVOICE 26-00100 VAT 4123456789 account 62011223344 PO-100 Net R 200.00 VAT R 30.00 Total R 230.00"
        # Clean invoice with exact printed values passes
        ok = _inv(subtotal=200.0, vat=30.0, total=230.0)
        self.assertEqual(verify_grounding(ok, text), [])
        # Spoofed total=30.00 (matches inside '230.00' without boundary checks!) MUST be caught
        spoof_amt = _inv(subtotal=200.0, vat=30.0, total=130.0)
        self.assertIn("total", verify_grounding(spoof_amt, text))
        # Spoofed account '1122' (substring of '62011223344') MUST be caught
        spoof_acct = _inv(subtotal=200.0, vat=30.0, total=230.0, account_number="1122")
        self.assertIn("account_number", verify_grounding(spoof_acct, text))
        # Missing/blank required fields MUST be flagged
        blank = _inv(subtotal=200.0, vat=30.0, total=230.0, vat_number="", invoice_number="")
        self.assertTrue({"vat_number", "invoice_number"} <= set(verify_grounding(blank, text)))

    def test_owasp_csv_formula_neutralisation(self):
        for payload in ("=HYPERLINK(\"http://x\")", "+1+1", "-2+3", "@SUM(A1)", "\t=CMD", "  =SUM(1,2)"):
            with self.subTest(payload=payload):
                self.assertTrue(safe_csv_cell(payload).startswith("'"))
        rows = xero_rows(_inv(supplier="\t=HYPERLINK(\"http://evil\")"), 30)
        self.assertTrue(rows[0]["*ContactName"].startswith("'\t=HYPERLINK"))

    def test_priority_ranking(self):
        self.assertEqual(priority_for(["BANK_DETAILS_CHANGED", "VAT_MATH"]), "CRITICAL")
        self.assertEqual(priority_for(["DUPLICATE"]), "CRITICAL")
        self.assertEqual(priority_for(["QTY_NOT_RECEIVED"]), "HIGH")
        self.assertEqual(priority_for(["VAT_MATH"]), "MEDIUM")

    def test_apply_decisions_idempotent_bec_guard_bom_semicolon_and_audit_log(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            data_dir = root / "data"
            out_dir = root / "out"
            data_dir.mkdir()
            out_dir.mkdir()

            with (data_dir / "vendors.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(VENDORS[0]))
                w.writeheader()
                w.writerows(VENDORS)

            inv_ok = _inv(invoice_number="26-00901")
            inv_bec = _inv(invoice_number="26-00902", account_number="9999999999")
            (out_dir / "results_rules.json").write_text(
                json.dumps(
                    {
                        "meta": {"extractor": "rules"},
                        "results": [
                            {"file": "INV_901.pdf", "extracted": inv_ok},
                            {"file": "INV_902.pdf", "extracted": inv_bec},
                        ],
                    }
                ),
                encoding="utf-8",
            )

            # Save exceptions CSV with UTF-8 BOM and South African semicolon delimiters
            exc_csv = (
                "\ufeffpriority;file;supplier;invoice_number;total;flags;why;decision;reviewer_note\n"
                "HIGH;INV_901.pdf;Karoo Office Supplies (Pty) Ltd;26-00901;460.0;PRICE_ABOVE_PO;Price;APPROVE;Manager ok\n"
                "CRITICAL;INV_902.pdf;Karoo Office Supplies (Pty) Ltd;26-00902;460.0;BANK_DETAILS_CHANGED;Fraud;APPROVE;\n"
            )
            (out_dir / "exceptions_rules.csv").write_bytes(exc_csv.encode("utf-8"))

            # First run: exports INV_901, blocks INV_902 due to missing bank-change verification note
            c1 = apply_decisions("rules", out_dir=out_dir, data_dir=data_dir)
            self.assertEqual(c1["exported"], 1)
            self.assertEqual(c1["blocked_missing_note"], 1)
            self.assertEqual(c1["already_exported"], 0)

            # Second run (idempotency): INV_901 must NOT be exported a second time!
            c2 = apply_decisions("rules", out_dir=out_dir, data_dir=data_dir)
            self.assertEqual(c2["exported"], 0)
            self.assertEqual(c2["already_exported"], 1)
            self.assertEqual(c2["blocked_missing_note"], 1)

            xero_lines = (out_dir / "xero_bills_import_rules.csv").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(xero_lines), 2)  # header + exactly 1 line

            # Audit log recorded every processed decision
            log_lines = (out_dir / "decisions_log_rules.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(log_lines), 4)  # 2 decisions x 2 runs

    def test_rules_extract_supports_both_pypdf4_and_pypdf7_table_layouts(self):
        v7_text = (
            "Tax Invoice\nFrom: Highveld IT Hardware (Pty) Ltd  |  VAT number 4698716897\n"
            "Invoice # 06-75329    Issued 02 November 2026\nPurchase order: PO-26001\n"
            "24-inch monitor 1 R 3 299.00 R 3 299.00\n"
            "Net R 3 299.00\nVAT R 494.85\nAmount payable R 3 793.85\n"
            "Banking details: FNB, account 62998812004\n"
        )
        v4_text = (
            "Tax Invoice\nFrom: Highveld IT Hardware (Pty) Ltd  |  VAT number 4698716897\n"
            "Invoice # 06-75329    Issued 02 November 2026\nPurchase order: PO-26001\n"
            "24-inch monitor\n1\nR 3 299.00\nR 3 299.00\n"
            "Net\nR 3 299.00\nVAT\nR 494.85\nAmount payable\nR 3 793.85\n"
            "Banking details: FNB, account 62998812004\n"
        )
        for txt in (v7_text, v4_text):
            d = rules_extract(txt)
            self.assertEqual(len(d["lines"]), 1)
            self.assertEqual(d["subtotal"], 3299.0)
            self.assertEqual(d["vat"], 494.85)
            self.assertEqual(d["total"], 3793.85)
            self.assertEqual(verify_grounding(d, txt), [])


if __name__ == "__main__":
    unittest.main()
