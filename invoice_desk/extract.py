"""Turn an invoice PDF into structured fields.

Two extractors share one output shape:
- bedrock: an LLM on Amazon Bedrock (Amazon Nova) reads the invoice text. Handles any layout.
- rules:   regular expressions for the three sample layouts. Offline fallback and test baseline.
Whatever the extractor returns is then checked against the PDF text (verify_grounding), so a field
the model invented is caught before any business check relies on it.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import time

from pypdf import PdfReader

FIELDS = [
    "supplier",
    "vat_number",
    "invoice_number",
    "invoice_date",
    "po_number",
    "lines",
    "subtotal",
    "vat",
    "total",
    "bank",
    "account_number",
]

PROMPT = """You extract data from a South African supplier invoice for an accounts-payable team.
Return ONLY a JSON object with these keys:
supplier (string), vat_number (string, digits only), invoice_number (string), invoice_date (YYYY-MM-DD),
po_number (string, "" if none quoted), lines (list of {description, quantity, unit_price}),
subtotal (number, excl. VAT), vat (number), total (number, incl. VAT), bank (string), account_number (string, digits only).
Copy values exactly as printed; amounts as plain numbers without "R" or spaces. Do not calculate or correct anything:
if the invoice's own figures are wrong, copy them as printed.

INVOICE TEXT:
"""

# (region, model id) pairs to try in order. New AWS accounts get small daily Bedrock quotas that differ by
# model and region, so the first one that answers is used for the whole run.
CANDIDATES = [
    ("eu-north-1", "eu.amazon.nova-lite-v1:0"),
    ("eu-north-1", "eu.amazon.nova-micro-v1:0"),
    ("us-east-1", "us.amazon.nova-lite-v1:0"),
    ("us-east-1", "amazon.nova-lite-v1:0"),
    ("us-east-1", "us.amazon.nova-micro-v1:0"),
    ("us-east-1", "amazon.nova-micro-v1:0"),
    ("us-east-1", "global.amazon.nova-2-lite-v1:0"),
    ("us-east-1", "us.amazon.nova-2-lite-v1:0"),
    ("eu-west-1", "eu.amazon.nova-lite-v1:0"),
    ("us-west-2", "us.amazon.nova-lite-v1:0"),
]


def pdf_text(path) -> str:
    return "\n".join(p.extract_text() or "" for p in PdfReader(str(path)).pages)


def _num(s):
    return float(str(s).replace("R", "").replace(" ", "").replace(",", "").strip())


def parse_json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.DOTALL)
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
    out["lines"] = [
        {
            "description": str(line.get("description", "")).strip(),
            "quantity": _num(line.get("quantity", 0)),
            "unit_price": _num(line.get("unit_price", 0)),
        }
        for line in (out["lines"] or [])
    ]
    return out


class BedrockExtractor:
    def __init__(self, region: str | None = None, model: str | None = None):
        import boto3
        from botocore.config import Config

        self._boto3, self._cfg = boto3, Config(retries={"max_attempts": 4, "mode": "adaptive"})
        self.candidates = [(region or "eu-north-1", model)] if model else CANDIDATES
        self.model = self.region = None
        self.tried: list[str] = []

    def _ask(self, region, model, text):
        client = self._boto3.client("bedrock-runtime", region_name=region, config=self._cfg)
        r = client.converse(
            modelId=model,
            messages=[{"role": "user", "content": [{"text": PROMPT + text}]}],
            inferenceConfig={"maxTokens": 1200, "temperature": 0},
        )
        return r["output"]["message"]["content"][0]["text"]

    def __call__(self, text: str) -> dict:
        if self.model:
            return normalise(parse_json(self._ask(self.region, self.model, text)))
        for region, model in self.candidates:
            try:
                reply = self._ask(region, model, text)
            except Exception as e:  # noqa: BLE001 - provider/region quota or endpoint errors
                self.tried.append(f"{region}/{model}: {type(e).__name__}: {str(e)[:120]}")
                continue
            self.region, self.model = region, model
            return normalise(parse_json(reply))
        raise RuntimeError("no Bedrock model answered: " + " | ".join(self.tried))


class GeminiExtractor:
    """Same prompt and output as BedrockExtractor, on Google's Gemini API (key in GEMINI_API_KEY)."""

    def __init__(self, model: str | None = None):
        self.model = model or os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
        self.region = "google"
        self.key = os.environ["GEMINI_API_KEY"]

    def __call__(self, text: str) -> dict:
        import requests

        body = {
            "contents": [{"role": "user", "parts": [{"text": PROMPT + text}]}],
            "generationConfig": {
                "temperature": 0,
                "maxOutputTokens": 1200,
                "responseMimeType": "application/json",
            },
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        for attempt in range(6):
            r = requests.post(url, headers={"x-goog-api-key": self.key}, json=body, timeout=120)
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(min(120, 10 * 2**attempt))
                continue
            r.raise_for_status()
            parts = r.json()["candidates"][0]["content"]["parts"]
            time.sleep(4.5)  # stay inside the free tier's per-minute limit
            return normalise(parse_json("".join(p.get("text", "") for p in parts)))
        raise RuntimeError("Gemini: too many retries")


DATE_PATTERNS = [
    ("%d/%m/%Y", r"\d{2}/\d{2}/\d{4}"),
    ("%d %B %Y", r"\d{1,2} [A-Z][a-z]+ \d{4}"),
    ("%Y-%m-%d", r"\d{4}-\d{2}-\d{2}"),
]


def rules_extract(text: str) -> dict:
    def g(rx: str):
        m = re.search(rx, text)
        return m.group(1) if m else None

    d: dict = {}
    first_line = text.splitlines()[0] if text.splitlines() else ""
    d["supplier"] = g(r"From: (.+?)\s+\|") or (first_line.split(" . VAT")[0].split("VAT Reg")[0].strip())
    d["vat_number"] = g(r"VAT(?: Reg No:| number|) ?(\d{9,11})")
    d["invoice_number"] = g(r"(?:Invoice No:|Invoice #|INVOICE) ?(\d{2}-\d{5})")
    d["po_number"] = g(r"(PO-\d{5})") or ""
    d["invoice_date"] = None
    for fmt, rx in DATE_PATTERNS:
        m = re.search(rx, text)
        if m:
            d["invoice_date"] = dt.datetime.strptime(m.group(0), fmt).date().isoformat()  # noqa: DTZ007
            break
    lines, rows = [], text.splitlines()
    # Modern pypdf (>= 6/7) emits table rows on a single line: "<desc> <qty> R <unit> R <amount>"
    for row in rows:
        m = re.match(r"^(.+?)\s+(\d+)\s+R\s+([\d ]+\.\d{2})\s+R\s+([\d ]+\.\d{2})$", row.strip())
        if m:
            lines.append({"description": m.group(1).strip(), "quantity": m.group(2), "unit_price": m.group(3)})
    # Fallback for older pypdf (4/5) that emits each table cell on its own line
    if not lines:
        for i in range(len(rows) - 3):
            if re.fullmatch(r"\d+", rows[i + 1].strip()) and rows[i + 2].startswith("R ") and rows[i + 3].startswith("R "):
                lines.append({"description": rows[i].strip(), "quantity": rows[i + 1], "unit_price": rows[i + 2]})
    d["lines"] = lines
    amts = re.findall(
        r"(?:^|\n)(?:Subtotal \(excl\. VAT\)|Net|Sub-total|VAT @ 15%|VAT|Value-added tax|TOTAL DUE|Amount payable|Total incl\. VAT)\s+R ([\d ]+\.\d{2})",
        text,
    )
    d["subtotal"], d["vat"], d["total"] = (amts + [None, None, None])[:3]
    d["bank"] = g(r"Banking details: (.+?), account")
    d["account_number"] = g(r"account (\d+)")
    return normalise(d)


def _digit_token_present(digits: str, text: str) -> bool:
    """Match a digit sequence at digit boundaries, allowing spaces or hyphens inside the printed number."""
    if not digits:
        return False
    pattern = r"(?<!\d)" + r"[\s\-]*".join(re.escape(ch) for ch in digits) + r"(?!\d)"
    return bool(re.search(pattern, text))


def _amount_present(val: float, text: str) -> bool:
    """Match a 2-decimal Rand amount at digit boundaries, allowing space or comma thousands separators."""
    formatted = f"{val:,.2f}"  # e.g. '1,234.56' or '230.00'
    int_part, dec_part = formatted.split(".")
    groups = int_part.split(",")
    int_rx = r"[\s,]?".join(re.escape(g) for g in groups)
    pattern = rf"(?<!\d){int_rx}\.{re.escape(dec_part)}(?!\d)"
    return bool(re.search(pattern, text))


def verify_grounding(fields: dict, text: str) -> list[str]:
    """Fields whose value does not appear at proper token boundaries in the invoice text."""
    bad: list[str] = []
    for k in ("vat_number", "account_number"):
        val = str(fields.get(k) or "").strip()
        if not val or not _digit_token_present(val, text):
            bad.append(k)
    inv_no = str(fields.get("invoice_number") or "").strip()
    if not inv_no or not re.search(rf"(?<![A-Za-z0-9]){re.escape(inv_no)}(?![A-Za-z0-9])", text):
        bad.append("invoice_number")
    po_no = str(fields.get("po_number") or "").strip()
    if po_no and not re.search(rf"(?<![A-Za-z0-9]){re.escape(po_no)}(?![A-Za-z0-9])", text):
        bad.append("po_number")
    for k in ("subtotal", "vat", "total"):
        v = fields.get(k)
        if v is None or not _amount_present(float(v), text):
            bad.append(k)
    return bad
