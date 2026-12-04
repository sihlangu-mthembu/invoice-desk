"""Builds the synthetic test set: 8 suppliers, purchase orders, goods-received notes and 50 supplier invoices (PDF)
in three different layouts, with known errors planted in some of them. All companies and numbers are fictional.

Usage:  python generate_data.py      (fixed seed, so the data is identical on every run)
Writes: data/vendors.csv, data/purchase_orders.csv, data/goods_received.csv, data/invoices/*.pdf,
        data/labels.json (the answer key: true field values and planted issues; the pipeline never reads it)
"""
import csv
import datetime as dt
import json
import pathlib
import random

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

ROOT = pathlib.Path(__file__).resolve().parent
DATA = ROOT / "data"
rng = random.Random(2026)


def vat_number():
    # SA VAT numbers: 10 digits starting with 4
    return "4" + "".join(str(rng.randint(0, 9)) for _ in range(9))


VENDORS = [
    ("V001", "Karoo Office Supplies (Pty) Ltd", "Office supplies", "FNB", "62845511023"),
    ("V002", "Umoya Cloud Services (Pty) Ltd", "Software licences", "Standard Bank", "071234556"),
    ("V003", "Blue Crane Logistics CC", "Courier services", "Nedbank", "1098776543"),
    ("V004", "Mbali Catering Co.", "Catering", "Capitec", "1452368790"),
    ("V005", "Fynbos Facilities Management", "Cleaning services", "ABSA", "4087766512"),
    ("V006", "Highveld IT Hardware (Pty) Ltd", "IT hardware", "FNB", "62998812004"),
    ("V007", "Ubuntu Print & Brand", "Printing", "Standard Bank", "072551908"),
    ("V008", "Nkosi Security Services", "Security services", "Nedbank", "1177665432"),
]
ITEMS = {
    "V001": [("A4 paper (box of 5 reams)", 289.0), ("Toner cartridge", 1450.0), ("Ballpoint pens (box)", 95.0)],
    "V002": [("CRM licence (per user, monthly)", 420.0), ("Cloud storage 1 TB (monthly)", 310.0)],
    "V003": [("Same-day courier (Gauteng)", 185.0), ("Overnight courier (national)", 240.0)],
    "V004": [("Lunch platter (per head)", 145.0), ("Coffee and tea service (per head)", 38.0)],
    "V005": [("Office cleaning (monthly)", 9800.0), ("Window cleaning (per visit)", 2600.0)],
    "V006": [("Business laptop 14-inch", 15900.0), ("24-inch monitor", 3299.0), ("Docking station", 2150.0)],
    "V007": [("Branded notebooks (per 50)", 1750.0), ("Pull-up banner", 1290.0)],
    "V008": [("Guarding, day shift (monthly)", 18500.0), ("Alarm response (monthly)", 650.0)],
}
vendors = []
for vid, name, cat, bank, acc in VENDORS:
    vendors.append({"vendor_id": vid, "name": name, "category": cat, "vat_number": vat_number(),
                    "bank": bank, "account_number": acc, "payment_terms_days": rng.choice([30, 30, 45, 60])})

ISSUES = ["VAT_MATH", "TOTAL_MATH", "INVALID_VAT_NUMBER", "VAT_NUMBER_MISMATCH", "DUPLICATE", "NO_PO",
          "PRICE_ABOVE_PO", "QTY_NOT_RECEIVED", "BANK_DETAILS_CHANGED"]
# 50 invoices: 22 clean, 28 with one planted issue (a few get a second), spread across issue types
plan = [[] for _ in range(22)] + [[ISSUES[i % len(ISSUES)]] for i in range(28)]
for k in (23, 31, 40):
    extra = ISSUES[(k * 3) % len(ISSUES)]
    if extra not in plan[k] and extra != "DUPLICATE":
        plan[k].append(extra)
rng.shuffle(plan)

pos, grns, labels = [], [], []
base_day = dt.date(2026, 11, 2)
seen = []  # earlier invoices that a DUPLICATE can copy
for n, issues in enumerate(plan, start=1):
    v = vendors[(n * 5) % len(vendors)]
    if "DUPLICATE" in issues and seen:
        src = rng.choice(seen)
        inv = json.loads(json.dumps(src["true"]))
        inv["file"] = f"INV_{n:03d}.pdf"
        inv["layout"] = (n % 3)
        labels.append({"file": inv["file"], "issues": issues, "true": inv, "duplicate_of": src["true"]["file"]})
        continue
    lines = []
    for item, price in rng.sample(ITEMS[v["vendor_id"]], k=min(2, len(ITEMS[v["vendor_id"]]))):
        lines.append({"description": item, "quantity": rng.choice([1, 2, 3, 5, 10]), "unit_price": price})
    po = f"PO-{26000 + n}"
    pos += [{"po_number": po, "vendor_id": v["vendor_id"], "description": l["description"],
             "quantity": l["quantity"], "unit_price": l["unit_price"]} for l in lines]
    for l in lines:
        grns.append({"po_number": po, "description": l["description"], "quantity_received": l["quantity"]})
    inv_lines = json.loads(json.dumps(lines))
    if "PRICE_ABOVE_PO" in issues:
        inv_lines[0]["unit_price"] = round(inv_lines[0]["unit_price"] * rng.choice([1.08, 1.12, 1.15]), 2)
    if "QTY_NOT_RECEIVED" in issues:
        inv_lines[0]["quantity"] += rng.choice([1, 2, 5])
    subtotal = round(sum(l["quantity"] * l["unit_price"] for l in inv_lines), 2)
    vat = round(subtotal * 0.15, 2)
    if "VAT_MATH" in issues:
        vat = round(subtotal * rng.choice([0.14, 0.16, 0.125]), 2)
    total = round(subtotal + vat, 2)
    if "TOTAL_MATH" in issues:
        total = round(total + rng.choice([100.0, 450.0, 1000.0]), 2)
    vat_no = v["vat_number"]
    if "INVALID_VAT_NUMBER" in issues:
        vat_no = rng.choice(["3" + vat_no[1:], vat_no[:-1], vat_no + "7"])
    if "VAT_NUMBER_MISMATCH" in issues:
        vat_no = vat_number()
    bank = v["account_number"]
    if "BANK_DETAILS_CHANGED" in issues:
        bank = "".join(str(rng.randint(0, 9)) for _ in range(len(bank)))
    date = base_day + dt.timedelta(days=n // 2)
    inv = {"file": f"INV_{n:03d}.pdf", "layout": n % 3, "supplier": v["name"], "vat_number": vat_no,
           "invoice_number": f"{v['vendor_id'][-2:]}-{rng.randint(10000, 99999)}", "invoice_date": date.isoformat(),
           "po_number": "" if "NO_PO" in issues else po, "lines": inv_lines, "subtotal": subtotal, "vat": vat,
           "total": total, "bank": v["bank"], "account_number": bank}
    if "NO_PO" in issues:
        pos = [p for p in pos if p["po_number"] != po]
        grns = [g for g in grns if g["po_number"] != po]
    labels.append({"file": inv["file"], "issues": issues, "true": inv})
    if not issues:
        seen.append({"true": inv})


def money(x):
    return f"R {x:,.2f}".replace(",", " ")


def draw(inv):
    c = canvas.Canvas(str(DATA / "invoices" / inv["file"]), pagesize=A4)
    w, h = A4
    lay = inv["layout"]
    d = dt.date.fromisoformat(inv["invoice_date"])
    datestr = [d.strftime("%d/%m/%Y"), d.strftime("%d %B %Y"), d.isoformat()][lay]
    y = h - 60
    c.setFont("Helvetica-Bold", 16)
    if lay == 0:
        c.drawString(50, y, inv["supplier"]); c.setFont("Helvetica", 10)
        c.drawString(50, y - 16, f"VAT Reg No: {inv['vat_number']}")
        c.setFont("Helvetica-Bold", 14); c.drawRightString(w - 50, y, "TAX INVOICE")
        c.setFont("Helvetica", 10)
        c.drawRightString(w - 50, y - 16, f"Invoice No: {inv['invoice_number']}")
        c.drawRightString(w - 50, y - 30, f"Date: {datestr}")
        c.drawRightString(w - 50, y - 44, f"Your Order Ref: {inv['po_number'] or '-'}")
    elif lay == 1:
        c.drawCentredString(w / 2, y, "Tax Invoice"); c.setFont("Helvetica", 10)
        c.drawString(50, y - 30, f"From: {inv['supplier']}  |  VAT number {inv['vat_number']}")
        c.drawString(50, y - 46, f"Invoice # {inv['invoice_number']}    Issued {datestr}")
        if inv["po_number"]:
            c.drawString(50, y - 62, f"Purchase order: {inv['po_number']}")
    else:
        c.setFont("Helvetica", 9)
        c.drawString(50, y, f"{inv['supplier'].upper()} . VAT {inv['vat_number']}")
        c.setFont("Helvetica-Bold", 13); c.drawString(50, y - 22, f"INVOICE {inv['invoice_number']}")
        c.setFont("Helvetica", 9)
        c.drawString(50, y - 38, f"Date of issue: {datestr}   PO: {inv['po_number'] or 'none quoted'}")
    c.setFont("Helvetica", 10)
    c.drawString(50, h - 140, "Bill to: Mthembu Advisory (Pty) Ltd, Cape Town")
    y = h - 180
    c.setFont("Helvetica-Bold", 10)
    for x, t in ((50, "Description"), (330, "Qty"), (390, "Unit price"), (490, "Amount")):
        c.drawString(x, y, t)
    c.setFont("Helvetica", 10)
    for l in inv["lines"]:
        y -= 18
        c.drawString(50, y, l["description"]); c.drawString(330, y, str(l["quantity"]))
        c.drawString(390, y, money(l["unit_price"])); c.drawString(490, y, money(l["quantity"] * l["unit_price"]))
    y -= 36
    labels_ = [("Subtotal (excl. VAT)", "VAT @ 15%", "TOTAL DUE"), ("Net", "VAT", "Amount payable"),
               ("Sub-total", "Value-added tax", "Total incl. VAT")][lay]
    for lab, val in zip(labels_, (inv["subtotal"], inv["vat"], inv["total"])):
        c.drawString(330, y, lab); c.drawRightString(w - 50, y, money(val)); y -= 16
    c.drawString(50, 90, f"Banking details: {inv['bank']}, account {inv['account_number']}")
    c.drawString(50, 76, "Payment terms as agreed. Thank you for your business.")
    c.save()


for lab in labels:
    draw(lab["true"])
fields = lambda rows: list(rows[0].keys())
for name, rows in (("vendors", vendors), ("purchase_orders", pos), ("goods_received", grns)):
    with open(DATA / f"{name}.csv", "w", newline="", encoding="utf-8") as f:
        wr = csv.DictWriter(f, fieldnames=fields(rows)); wr.writeheader(); wr.writerows(rows)
(DATA / "labels.json").write_text(json.dumps(labels, indent=1), encoding="utf-8")
counts = {}
for lab in labels:
    for i in lab["issues"]:
        counts[i] = counts.get(i, 0) + 1
print(f"{len(labels)} invoices, {sum(1 for l in labels if not l['issues'])} clean; planted: {counts}")
