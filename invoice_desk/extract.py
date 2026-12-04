"""Turn an invoice PDF into structured fields.

Two extractors share one output shape:
- bedrock: an LLM on Amazon Bedrock (Amazon Nova) reads the invoice text. Handles any layout.
- rules:   regular expressions for the three sample layouts. Offline fallback and test baseline.
Whatever the extractor returns is then checked against the PDF text (verify_grounding), so a field
the model invented is caught before any business check relies on it.
"""
import json
import re

from pypdf import PdfReader

FIELDS = ["supplier", "vat_number", "invoice_number", "invoice_date", "po_number", "lines",
          "subtotal", "vat", "total", "bank", "account_number"]

PROMPT = """You extract data from a South African supplier invoice for an accounts-payable team.
Return ONLY a JSON object with these keys:
supplier (string), vat_number (string, digits only), invoice_number (string), invoice_date (YYYY-MM-DD),
po_number (string, "" if none quoted), lines (list of {description, quantity, unit_price}),
subtotal (number, excl. VAT), vat (number), total (number, incl. VAT), bank (string), account_number (string, digits only).
Copy values exactly as printed; amounts as plain numbers without "R" or spaces. Do not calculate or correct anything:
if the invoice's own figures are wrong, copy them as printed.

INVOICE TEXT:
"""

MODELS = ["eu.amazon.nova-lite-v1:0", "amazon.nova-lite-v1:0", "eu.amazon.nova-micro-v1:0", "amazon.nova-micro-v1:0"]


def pdf_text(path) -> str:
    return "\n".join(p.extract_text() or "" for p in PdfReader(str(path)).pages)


def _num(s):
    return float(str(s).replace("R", "").replace(" ", "").replace(",", "").strip())


def parse_json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("no JSON object in model reply")
    return json.loads(m.group(0))


def normalise(d: dict) -> dict:
    out = {k: d.get(k) for k in FIELDS}
    for k in ("vat_number", "account_number"):
        out[k] = re.sub(r"\D", "", str(out[k] or ""))
    for k in ("subtotal", "vat", "total"):
        out[k] = _num(out[k]) if out[k] not in (None, "") else None
    out["po_number"] = (out["po_number"] or "").strip()
    out["lines"] = [{"description": str(l.get("description", "")).strip(), "quantity": _num(l.get("quantity", 0)),
                     "unit_price": _num(l.get("unit_price", 0))} for l in (out["lines"] or [])]
    return out


class BedrockExtractor:
    def __init__(self, region: str, model: str | None = None):
        import boto3
        self.client = boto3.client("bedrock-runtime", region_name=region)
        self.models = [model] if model else MODELS
        self.model = None

    def __call__(self, text: str) -> dict:
        last = None
        for m in ([self.model] if self.model else self.models):
            try:
                r = self.client.converse(modelId=m, messages=[{"role": "user", "content": [{"text": PROMPT + text}]}],
                                         inferenceConfig={"maxTokens": 1200, "temperature": 0})
                self.model = m
                reply = r["output"]["message"]["content"][0]["text"]
                return normalise(parse_json(reply))
            except Exception as e:  # try the next model id (availability differs by region/account)
                last = e
                if self.model:
                    raise
        raise RuntimeError(f"no Bedrock model worked: {last}")


DATE_PATTERNS = [("%d/%m/%Y", r"\d{2}/\d{2}/\d{4}"), ("%d %B %Y", r"\d{1,2} [A-Z][a-z]+ \d{4}"), ("%Y-%m-%d", r"\d{4}-\d{2}-\d{2}")]


def rules_extract(text: str) -> dict:
    import datetime as dt
    g = lambda rx: (re.search(rx, text) or [None, None])[1]
    d = {}
    d["supplier"] = g(r"From: (.+?)\s+\|") or (text.splitlines()[0].split(" . VAT")[0].split("VAT Reg")[0].strip())
    d["vat_number"] = g(r"VAT(?: Reg No:| number|) ?(\d{9,11})")
    d["invoice_number"] = g(r"(?:Invoice No:|Invoice #|INVOICE) ?(\d{2}-\d{5})")
    d["po_number"] = g(r"(PO-\d{5})") or ""
    d["invoice_date"] = None
    for fmt, rx in DATE_PATTERNS:
        m = re.search(rx, text)
        if m:
            d["invoice_date"] = dt.datetime.strptime(m.group(0), fmt).date().isoformat(); break
    lines, rows = [], text.splitlines()
    for i in range(len(rows) - 3):
        if re.fullmatch(r"\d+", rows[i + 1].strip()) and rows[i + 2].startswith("R ") and rows[i + 3].startswith("R "):
            lines.append({"description": rows[i].strip(), "quantity": rows[i + 1], "unit_price": rows[i + 2]})
    d["lines"] = lines
    amts = re.findall(r"\n(?:Subtotal \(excl\. VAT\)|Net|Sub-total|VAT @ 15%|VAT|Value-added tax|TOTAL DUE|Amount payable|Total incl\. VAT)\nR ([\d ]+\.\d{2})", text)
    d["subtotal"], d["vat"], d["total"] = (amts + [None, None, None])[:3]
    d["bank"] = g(r"Banking details: (.+?), account")
    d["account_number"] = g(r"account (\d+)")
    return normalise(d)


def verify_grounding(fields: dict, text: str) -> list[str]:
    """Fields whose value does not appear in the invoice text: the extractor may have invented or 'fixed' them."""
    digits = re.sub(r"\D", "", text)
    flat = re.sub(r"\s", "", text)
    bad = []
    for k in ("vat_number", "account_number"):
        if fields.get(k) and fields[k] not in digits:
            bad.append(k)
    if fields.get("invoice_number") and fields["invoice_number"] not in text:
        bad.append("invoice_number")
    if fields.get("po_number") and fields["po_number"] not in text:
        bad.append("po_number")
    for k in ("subtotal", "vat", "total"):
        v = fields.get(k)
        if v is None or f"{v:,.2f}".replace(",", "") not in flat.replace(",", ""):
            bad.append(k)
    return bad
