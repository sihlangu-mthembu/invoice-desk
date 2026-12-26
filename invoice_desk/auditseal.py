"""What a chain of hashes can't show by itself.

Each entry of the audit log holds the hash of the one before, so an edited line is found. Two things are not: cutting off the last
entries leaves a shorter chain that is still whole, and anybody who can write the file can rewrite all of it and work the hashes
out again. Both need something the person changing the log doesn't have.

    the head        every run prints "entry 12, head 3f9c...". Keep that line with the signed-off report. Later,
                    --verify-audit LOG --audit-head 12:3f9c...  fails if entry 12 is gone or isn't the same
    the seal        with AUDIT_KEY set (a secret kept by somebody other than the user), each entry also gets a line in LOG.seal
                    that can't be made without the key
    the clock       an entry dated before the one above it is reported

Without a kept head or a key, the log shows careless changes, not a determined one. The same file in every tool with an audit log."""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import json
import os
import sys
from pathlib import Path


def _key() -> bytes:
    return os.environ.get("AUDIT_KEY", "").encode()


def _mac(key: bytes, seq, entry_hash: str, before: str) -> str:
    return hmac.new(key, f"{seq}|{entry_hash}|{before}".encode(), hashlib.sha256).hexdigest()


def _lines(p: Path) -> list[dict]:
    out = []
    for x in p.read_text(encoding="utf-8").splitlines() if p.exists() else []:
        try:
            r = json.loads(x) if x.strip() else None
        except json.JSONDecodeError:
            r = {}
        if r is not None:
            out.append(r if isinstance(r, dict) else {})
    return out


def seal(log, entry: dict) -> None:
    """After an entry is written: say what to keep, and seal it when there is a key."""
    print(f"Audit log: entry {entry['seq']}, head {entry['seq']}:{entry['entry_hash'][:16]}. Keep this line with the signed-off report.", file=sys.stderr)
    if key := _key():
        p = Path(f"{log}.seal")
        before = (_lines(p) or [{}])[-1].get("mac", "")
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"seq": entry["seq"], "entry_hash": entry["entry_hash"], "mac": _mac(key, entry["seq"], entry["entry_hash"], before)}, sort_keys=True) + "\n")


def problems(log, head: str | None = None) -> list[str]:
    p, out = Path(log), []
    if not p.exists():
        return []                                      # the chain check has said so
    rows = _lines(p)
    if not rows:
        out.append("the audit log is empty: an empty log proves nothing")
    last = ""
    for n, r in enumerate(rows, 1):
        t = str(r.get("timestamp_utc", "")).replace("Z", "+00:00")
        if t and last and t < last:
            out.append(f"line {n}: dated {t}, before the entry above it")
        last = t or last
    if head:
        n, _, h = head.partition(":")
        if not n.strip().isdigit() or len(h.strip()) < 12:
            out.append(f"the head to check must look like 12:3f9c0a1b2c3d, not {head!r}")
        elif int(n) > len(rows):
            out.append(f"entry {n} was in this log and is gone: it now ends at entry {len(rows)}")
        elif int(n) < 1 or not str(rows[int(n) - 1].get("entry_hash", "")).startswith(h.strip().lower()):
            out.append(f"entry {n} is not the one that was kept: the log has been rewritten")
    key, sealed = _key(), _lines(Path(f"{log}.seal"))
    if sealed and not key:
        out.append("this log is sealed: set AUDIT_KEY to check the seal")
    elif key:
        before, first = "", int(sealed[0].get("seq", 1) or 1) if sealed else 1
        if len(rows) != first - 1 + len(sealed):
            out.append(f"{len(rows)} entries and {len(sealed)} seals from entry {first}: entries were cut off, or written without the key")
        for s in sealed:
            n = s.get("seq")
            e = rows[n - 1].get("entry_hash") if isinstance(n, int) and 1 <= n <= len(rows) else None
            if e != s.get("entry_hash") or not hmac.compare_digest(str(s.get("mac", "")), _mac(key, n, str(s.get("entry_hash")), before)):
                out.append(f"entry {n}: the seal doesn't fit")
                break
            before = s["mac"]
    return out


def stricter(result, log, head: str | None = None):
    """Adds these checks to what the chain check returned: (ok, entries, errors), or an object with ok and errors."""
    more = problems(log, head)
    if isinstance(result, tuple):
        ok, n, errs = result
        return ok and not more, n, [*errs, *more]
    return dataclasses.replace(result, ok=result.ok and not more, errors=[*result.errors, *more])
