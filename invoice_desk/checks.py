"""Deterministic accounts-payable checks. No AI here: every flag comes from arithmetic or a lookup."""

from __future__ import annotations

import datetime as dt
import math
import re
from collections import defaultdict

TOL = 0.05  # rand rounding tolerance
PRICE_TOL = 0.02  # invoice price may exceed the PO price by at most 2%

REASONS = {
    "EXTRACTION_UNVERIFIED": "A field the AI returned does not appear on the invoice; check by hand",
    "EXTRACTION_FAILED": "Invoice extraction failed; check the PDF manually",
    "UNKNOWN_SUPPLIER": "Supplier is not in the vendor master",
    "INVALID_VAT_NUMBER": "VAT number is not a valid SA format (10 digits starting with 4)",
    "VAT_NUMBER_MISMATCH": "VAT number differs from the vendor master",
    "VAT_MATH": "VAT is not 15% of the subtotal",
    "TOTAL_MATH": "Lines, subtotal, VAT and total do not add up",
    "INVALID_LINE_OR_AMOUNT": "Invoice has no lines, or a non-positive quantity, unit price, or total",
    "INVALID_DATE": "Invoice date is missing, not a real date, or later than today",
    "VENDOR_MASTER_CLASH": "The vendor master holds this name, or this bank account, under more than one supplier",
    "POSSIBLE_DUPLICATE": "Same supplier, date and total as an earlier invoice, under another number",
    "MISSING_INVOICE_NUMBER": "Invoice number is blank",
    "DUPLICATE": "Same supplier and invoice number as an earlier invoice",
    "NO_PO": "No valid purchase order quoted",
    "LINE_NOT_ON_PO": "Invoice line item does not appear on the quoted purchase order",
    "PRICE_ABOVE_PO": "Unit price is more than 2% above the purchase order",
    "QTY_NOT_RECEIVED": "Quantity invoiced (including prior invoices on this PO) exceeds quantity received",
    "BANK_DETAILS_CHANGED": "Bank account differs from the vendor master (possible fraud)",
}

CRITICAL_FLAGS = frozenset({"BANK_DETAILS_CHANGED", "DUPLICATE", "UNKNOWN_SUPPLIER", "VENDOR_MASTER_CLASH"})
HIGH_FLAGS = frozenset(
    {
        "POSSIBLE_DUPLICATE",
        "QTY_NOT_RECEIVED",
        "PRICE_ABOVE_PO",
        "NO_PO",
        "LINE_NOT_ON_PO",
        "EXTRACTION_UNVERIFIED",
        "EXTRACTION_FAILED",
    }
)
PRIORITY_RANK = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2}

_KEY_RE = re.compile(r"\((pty)\)|\bltd\b|\bcc\b|\bco\b\.?|[^a-z0-9 ]")
_INV_NUM_RE = re.compile(r"[^a-z0-9]")
_VAT_RE = re.compile(r"4\d{9}")
_FORMULA_TRIGGERS = ("=", "+", "-", "@")
_CONTROL_PREFIXES = ("\t", "\r", "\n")


def _key(name: str) -> str:
    cleaned = _KEY_RE.sub(" ", (name or "").lower())
    return " ".join(cleaned.split())


def _inv_num_key(number: str) -> str:
    """Normalise invoice numbers so case, spaces, punctuation, leading zeros and look-alikes (O for 0, I or l for 1) still match."""
    flat = _INV_NUM_RE.sub("", (number or "").lower()).translate(str.maketrans("oil", "011"))
    return flat.lstrip("0") or flat


def valid_sa_vat(v: str) -> bool:
    return bool(_VAT_RE.fullmatch(v or ""))


def valid_iso_date(v: str | None) -> bool:
    if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v.strip()):
        return False
    try:
        dt.date.fromisoformat(v.strip())
    except ValueError:
        return False
    return True


def vendor_clashes(vendors: list[dict]) -> set[str]:
    """Names of suppliers that share a name or a bank account with another one: how a shadow supplier gets paid."""
    names, accounts = defaultdict(set), defaultdict(set)
    for v in vendors:
        names[_key(v["name"])].add(v["vendor_id"])
        accounts[v.get("account_number", "")].add(v["vendor_id"])
    return {_key(v["name"]) for v in vendors
            if len(names[_key(v["name"])]) > 1 or (v.get("account_number") and len(accounts[v["account_number"]]) > 1)}


_NEW_BANK = re.compile(
    r"\b(?:new|changed|updated|revised)\W+(?:\w+\W+){0,2}?(?:bank(?:ing)?\W+(?:details|account)|account\W+(?:details|number))\b"
    r"|\b(?:bank(?:ing)?\W+(?:details|account)|account\W+(?:details|number))\W+(?:\w+\W+){0,4}?(?:changed|updated)\b",
    re.IGNORECASE,
)


def says_bank_changed(text: str) -> bool:
    """The invoice itself announces new banking details, whatever account number was read from it."""
    return bool(_NEW_BANK.search(text))


def _bad_number(x) -> bool:
    try:
        return x is not None and not math.isfinite(float(x))
    except (TypeError, ValueError):
        return True


def priority_for(issues: list[str]) -> str:
    issue_set = set(issues)
    if issue_set & CRITICAL_FLAGS:
        return "CRITICAL"
    if issue_set & HIGH_FLAGS:
        return "HIGH"
    return "MEDIUM"


def safe_csv_cell(value):
    """OWASP CSV formula neutralisation: prefix =, +, -, @, control chars, or leading-space formulas."""
    if not isinstance(value, str) or not value:
        return value
    stripped = value.lstrip(" \t\r\n")
    if value[0] in _CONTROL_PREFIXES or value[0] in _FORMULA_TRIGGERS or stripped[:1] in _FORMULA_TRIGGERS:
        return "'" + value
    return value


class APIndex:
    """Pre-indexed O(1) lookup tables for month-end AP checking and cumulative PO tracking."""

    def __init__(self, vendors: list[dict], pos: list[dict], grns: list[dict]):
        self.clashes = vendor_clashes(vendors)
        self.vendors_by_key: dict[str, dict] = {}
        for v in vendors:
            self.vendors_by_key.setdefault(_key(v["name"]), v)
        self.seen_totals: set[tuple] = set()

        self.po_vendor: dict[str, set[str]] = defaultdict(set)
        self.po_lines: dict[tuple[str, str], dict] = {}
        for p in pos:
            po_num = p["po_number"]
            self.po_vendor[po_num].add(p["vendor_id"])
            self.po_lines[(po_num, p["description"].strip().lower())] = p

        self.grn_qty: dict[tuple[str, str], float] = defaultdict(float)
        for g in grns:
            self.grn_qty[(g["po_number"], g["description"].strip().lower())] += float(g["quantity_received"])

        self.seen_keys: set[tuple[str, str]] = set()
        self.billed_qty: dict[tuple[str, str], float] = defaultdict(float)

    def record(self, inv: dict, *, is_duplicate: bool = False) -> None:
        sup_key = _key(inv.get("supplier", ""))
        inv_key = _inv_num_key(inv.get("invoice_number", ""))
        if sup_key and inv_key:
            self.seen_keys.add((sup_key, inv_key))
        self.seen_totals.add((sup_key, inv.get("invoice_date"), inv.get("total")))
        po_num = (inv.get("po_number") or "").strip()
        if po_num and not is_duplicate:
            for line in inv.get("lines") or []:
                qty = float(line.get("quantity") or 0)
                if qty > 0:
                    desc_key = str(line.get("description", "")).strip().lower()
                    self.billed_qty[(po_num, desc_key)] += qty


def check(
    inv: dict,
    vendors: list,
    pos: list,
    grns: list,
    seen: list,
    unverified: list,
    *,
    index: APIndex | None = None,
    today: dt.date | None = None,
) -> list[str]:
    issues: list[str] = []
    if unverified:
        issues.append("EXTRACTION_UNVERIFIED")

    sup_key = _key(inv.get("supplier", ""))
    inv_num_key = _inv_num_key(inv.get("invoice_number", ""))
    if not inv_num_key:
        issues.append("MISSING_INVOICE_NUMBER")

    if "invoice_date" in inv and (not valid_iso_date(inv.get("invoice_date"))
                                  or (today and dt.date.fromisoformat(inv["invoice_date"].strip()) > today)):
        issues.append("INVALID_DATE")

    if index is not None:
        vendor = index.vendors_by_key.get(sup_key)
    else:
        vendor = next((v for v in vendors if _key(v["name"]) == sup_key), None)

    if not vendor:
        issues.append("UNKNOWN_SUPPLIER")

    vat_no = inv.get("vat_number") or ""
    if not valid_sa_vat(vat_no):
        issues.append("INVALID_VAT_NUMBER")
    elif vendor and vat_no != vendor["vat_number"]:
        issues.append("VAT_NUMBER_MISMATCH")

    sub, vat, tot = inv.get("subtotal"), inv.get("vat"), inv.get("total")
    lines = inv.get("lines") or []
    if (
        not lines
        or any(_bad_number(x) for x in (sub, vat, tot, *(line[k] for line in lines for k in ("quantity", "unit_price"))))
        or any(float(line["quantity"]) <= 0 or float(line["unit_price"]) < 0 for line in lines)
        or (tot is not None and float(tot) <= 0)
    ):
        issues.append("INVALID_LINE_OR_AMOUNT")

    if sub is not None and vat is not None and abs(vat - round(sub * 0.15, 2)) > TOL:
        issues.append("VAT_MATH")
    line_sum = round(sum(float(line["quantity"]) * float(line["unit_price"]) for line in lines), 2)
    if None in (sub, vat, tot) or abs(sub + vat - tot) > TOL or abs(line_sum - sub) > TOL:
        issues.append("TOTAL_MATH")

    if sup_key and inv_num_key:
        if index is not None:
            is_dup = (sup_key, inv_num_key) in index.seen_keys
        else:
            is_dup = any(
                s.get("supplier_key") == sup_key and _inv_num_key(s.get("invoice_number", "")) == inv_num_key
                for s in seen
            )
        if is_dup:
            issues.append("DUPLICATE")
        elif tot is not None and inv.get("invoice_date") and (
            (sup_key, inv["invoice_date"], tot) in index.seen_totals if index is not None
            else any(s.get("supplier_key") == sup_key and (s.get("invoice_date"), s.get("total")) == (inv["invoice_date"], tot) for s in seen)
        ):
            issues.append("POSSIBLE_DUPLICATE")
    if sup_key in (index.clashes if index is not None else vendor_clashes(vendors)):
        issues.append("VENDOR_MASTER_CLASH")

    po_num = (inv.get("po_number") or "").strip()
    if index is not None:
        po_vendors = index.po_vendor.get(po_num) if po_num else None
        po_valid = bool(po_vendors) and (not vendor or all(vid == vendor["vendor_id"] for vid in po_vendors))
    else:
        po_lines_list = [p for p in pos if p["po_number"] == po_num] if po_num else []
        po_valid = bool(po_lines_list) and (not vendor or all(p["vendor_id"] == vendor["vendor_id"] for p in po_lines_list))

    if not po_valid:
        issues.append("NO_PO")
    else:
        # Track quantities within this invoice too (in case the same line description appears twice on one invoice)
        inv_qty_by_desc: dict[str, float] = defaultdict(float)
        for line in lines:
            desc_key = str(line["description"]).strip().lower()
            qty = float(line["quantity"])
            unit_price = float(line["unit_price"])
            inv_qty_by_desc[desc_key] += qty

            if index is not None:
                po_line = index.po_lines.get((po_num, desc_key))
                received = index.grn_qty.get((po_num, desc_key))
                prior_billed = index.billed_qty.get((po_num, desc_key), 0.0)
            else:
                po_line = next((p for p in po_lines_list if p["description"].strip().lower() == desc_key), None)
                grn_matches = [
                    g for g in grns if g["po_number"] == po_num and g["description"].strip().lower() == desc_key
                ]
                received = sum(float(g["quantity_received"]) for g in grn_matches) if grn_matches else None
                prior_billed = sum(
                    float(sl.get("quantity") or 0)
                    for s in seen
                    if s.get("po_number") == po_num
                    for sl in (s.get("lines") or [])
                    if str(sl.get("description", "")).strip().lower() == desc_key
                )

            if po_line is None:
                issues.append("LINE_NOT_ON_PO")
            elif unit_price > float(po_line["unit_price"]) * (1 + PRICE_TOL):
                issues.append("PRICE_ABOVE_PO")

            if received is None or (prior_billed + inv_qty_by_desc[desc_key]) > received + 1e-9:
                issues.append("QTY_NOT_RECEIVED")

    if vendor and (inv.get("account_number") or "") != vendor["account_number"]:
        issues.append("BANK_DETAILS_CHANGED")

    out: list[str] = []
    for i in issues:
        if i not in out:
            out.append(i)
    return out
