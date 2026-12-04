"""Deterministic accounts-payable checks. No AI here: every flag comes from arithmetic or a lookup."""
import re

TOL = 0.05  # rand rounding tolerance
PRICE_TOL = 0.02  # invoice price may exceed the PO price by at most 2%

REASONS = {
    "EXTRACTION_UNVERIFIED": "A field the AI returned does not appear on the invoice; check by hand",
    "UNKNOWN_SUPPLIER": "Supplier is not in the vendor master",
    "INVALID_VAT_NUMBER": "VAT number is not a valid SA format (10 digits starting with 4)",
    "VAT_NUMBER_MISMATCH": "VAT number differs from the vendor master",
    "VAT_MATH": "VAT is not 15% of the subtotal",
    "TOTAL_MATH": "Lines, subtotal, VAT and total do not add up",
    "DUPLICATE": "Same supplier and invoice number as an earlier invoice",
    "NO_PO": "No valid purchase order quoted",
    "PRICE_ABOVE_PO": "Unit price is more than 2% above the purchase order",
    "QTY_NOT_RECEIVED": "Quantity invoiced is more than the quantity received",
    "BANK_DETAILS_CHANGED": "Bank account differs from the vendor master (possible fraud)",
}


def _key(name: str) -> str:
    name = re.sub(r"\((pty)\)|\bltd\b|\bcc\b|\bco\.?|[^a-z0-9 ]", " ", (name or "").lower())
    return " ".join(name.split())


def valid_sa_vat(v: str) -> bool:
    return bool(re.fullmatch(r"4\d{9}", v or ""))


def check(inv: dict, vendors: list, pos: list, grns: list, seen: list, unverified: list) -> list[str]:
    issues = []
    if unverified:
        issues.append("EXTRACTION_UNVERIFIED")
    vendor = next((v for v in vendors if _key(v["name"]) == _key(inv["supplier"])), None)
    if not vendor:
        issues.append("UNKNOWN_SUPPLIER")
    if not valid_sa_vat(inv["vat_number"]):
        issues.append("INVALID_VAT_NUMBER")
    elif vendor and inv["vat_number"] != vendor["vat_number"]:
        issues.append("VAT_NUMBER_MISMATCH")
    sub, vat, tot = inv["subtotal"], inv["vat"], inv["total"]
    if sub is not None and vat is not None and abs(vat - round(sub * 0.15, 2)) > TOL:
        issues.append("VAT_MATH")
    line_sum = round(sum(l["quantity"] * l["unit_price"] for l in inv["lines"]), 2)
    if None in (sub, vat, tot) or abs(sub + vat - tot) > TOL or abs(line_sum - sub) > TOL:
        issues.append("TOTAL_MATH")
    if any(s["supplier_key"] == _key(inv["supplier"]) and s["invoice_number"] == inv["invoice_number"] for s in seen):
        issues.append("DUPLICATE")
    po_lines = [p for p in pos if p["po_number"] == inv["po_number"]] if inv["po_number"] else []
    if not po_lines or (vendor and any(p["vendor_id"] != vendor["vendor_id"] for p in po_lines)):
        issues.append("NO_PO")
    else:
        for l in inv["lines"]:
            p = next((p for p in po_lines if p["description"].lower() == l["description"].lower()), None)
            g = next((g for g in grns if g["po_number"] == inv["po_number"] and g["description"].lower() == l["description"].lower()), None)
            if p and l["unit_price"] > float(p["unit_price"]) * (1 + PRICE_TOL):
                issues.append("PRICE_ABOVE_PO")
            if not g or l["quantity"] > float(g["quantity_received"]):
                issues.append("QTY_NOT_RECEIVED")
    if vendor and inv["account_number"] != vendor["account_number"]:
        issues.append("BANK_DETAILS_CHANGED")
    out = []
    for i in issues:
        if i not in out:
            out.append(i)
    return out
