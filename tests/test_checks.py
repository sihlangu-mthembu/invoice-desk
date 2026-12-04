import unittest

from invoice_desk.checks import check, valid_sa_vat
from invoice_desk.extract import verify_grounding

V = [{"vendor_id": "V1", "name": "Karoo Office Supplies (Pty) Ltd", "vat_number": "4123456789", "account_number": "111"}]
PO = [{"po_number": "PO-1", "vendor_id": "V1", "description": "Toner", "quantity": "2", "unit_price": "100"}]
GRN = [{"po_number": "PO-1", "description": "Toner", "quantity_received": "2"}]


def inv(**kw):
    d = {"supplier": "KAROO OFFICE SUPPLIES", "vat_number": "4123456789", "invoice_number": "01-1", "po_number": "PO-1",
         "lines": [{"description": "Toner", "quantity": 2, "unit_price": 100.0}], "subtotal": 200.0, "vat": 30.0,
         "total": 230.0, "account_number": "111"}
    d.update(kw)
    return d


class Checks(unittest.TestCase):
    def run_check(self, i, seen=()):
        return check(i, V, PO, GRN, list(seen), [])

    def test_clean_invoice_passes(self):
        self.assertEqual(self.run_check(inv()), [])

    def test_vat_number_format(self):
        self.assertTrue(valid_sa_vat("4123456789"))
        for bad in ("3123456789", "412345678", "41234567890"):
            self.assertFalse(valid_sa_vat(bad))

    def test_each_rule_fires(self):
        cases = {
            "VAT_MATH": inv(vat=32.0, total=232.0),
            "TOTAL_MATH": inv(total=330.0),
            "INVALID_VAT_NUMBER": inv(vat_number="312345678"),
            "VAT_NUMBER_MISMATCH": inv(vat_number="4999999999"),
            "NO_PO": inv(po_number="PO-404"),
            "PRICE_ABOVE_PO": inv(lines=[{"description": "Toner", "quantity": 2, "unit_price": 110.0}], subtotal=220.0, vat=33.0, total=253.0),
            "QTY_NOT_RECEIVED": inv(lines=[{"description": "Toner", "quantity": 3, "unit_price": 100.0}], subtotal=300.0, vat=45.0, total=345.0),
            "BANK_DETAILS_CHANGED": inv(account_number="999"),
        }
        for issue, i in cases.items():
            with self.subTest(issue):
                self.assertIn(issue, self.run_check(i))

    def test_duplicate(self):
        self.assertIn("DUPLICATE", self.run_check(inv(), seen=[{"supplier_key": "karoo office supplies", "invoice_number": "01-1"}]))

    def test_price_within_tolerance_is_fine(self):
        i = inv(lines=[{"description": "Toner", "quantity": 2, "unit_price": 101.0}], subtotal=202.0, vat=30.3, total=232.3)
        self.assertEqual(self.run_check(i), [])

    def test_invented_values_are_caught(self):
        text = "INVOICE 01-1 VAT 4123456789 account 111 Sub-total R 200.00 VAT R 30.00 Total R 230.00 PO-1"
        self.assertEqual(verify_grounding(inv(), text), [])
        self.assertEqual(set(verify_grounding(inv(total=999.0, vat_number="4000000000"), text)), {"total", "vat_number"})


if __name__ == "__main__":
    unittest.main()
