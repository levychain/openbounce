"""Read bounce emails: the answer when you can't ask the mail server yourself.

When port 25 is blocked, or a security gateway accepts everything, the real
verdict arrives later as a bounce ("Mail Delivery System", "Undeliverable",
"Delivery Status Notification"). This turns those into per-address results.
No network needed: paste the text or pass .eml files.

    openbounce bounce bounce1.eml bounce2.eml
    pbpaste | openbounce bounce
"""

from __future__ import annotations

import email
import re
from email import policy
from typing import Iterable, Union

from .verifier import UNDELIVERABLE, UNKNOWN, VerificationResult, classify_rejection

_ADDR = r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"
_RECIPIENT_PATTERNS = [
    rf"Final-Recipient:\s*rfc822;\s*<?({_ADDR})",
    rf"Original-Recipient:\s*rfc822;\s*<?({_ADDR})",
    rf"message to\s*<?({_ADDR})>?\s*(?:was|could not|couldn't)",
    rf"<({_ADDR})>\s*(?:was undeliverable|could not be delivered|:)",
    rf"wasn't delivered to\s*<?({_ADDR})",
    rf"(?:delivery|deliver) to the following recipients? (?:failed|has failed)[^@]*?({_ADDR})",
    rf"couldn't be delivered to\s*<?({_ADDR})",
    rf"^\s*<?({_ADDR})>?\s*$",
]
_SMTP_CODE = re.compile(r"(?<![\d.])([45]\d\d)(?=[\s\-'\"])")
_ENH_STATUS = re.compile(r"(?<![\d.])([245])\.(\d{1,3})\.(\d{1,3})(?![\d.])")


def read_bounce(raw: Union[str, bytes]) -> list[VerificationResult]:
    """Every failed recipient found in one bounce message (raw .eml or pasted text)."""
    text, dsn = _flatten(raw)
    results: dict[str, VerificationResult] = {}

    # Structured DSN parts (RFC 3464) first: one block per recipient.
    for block in dsn:
        addr = _first(rf"Final-Recipient:\s*rfc822;\s*<?({_ADDR})", block) or _first(rf"Original-Recipient:\s*rfc822;\s*<?({_ADDR})", block)
        if not addr:
            continue
        action = (_first(r"Action:\s*(\w+)", block) or "").lower()
        diag = _first(r"Diagnostic-Code:\s*[\w-]+;\s*(.+(?:\n[ \t].+)*)", block) or ""
        status = _first(r"Status:\s*([245]\.\d{1,3}\.\d{1,3})", block) or ""
        results[addr.lower()] = _verdict(addr, " ".join(diag.split()), status, delayed=action == "delayed")

    # Human-readable bounces (Gmail, Outlook, Postfix, Exim, pasted screenshots).
    if not results:
        for pat in _RECIPIENT_PATTERNS:
            for m in re.finditer(pat, text, re.IGNORECASE | re.MULTILINE):
                addr = m.group(1)
                if addr.lower() in results or _is_system_address(addr):
                    continue
                window = text[m.start(): m.start() + 900]
                status = (_ENH_STATUS.search(window) or [None])[0] or ""
                delayed = bool(re.search(r"delayed|will (?:retry|keep trying)|not yet been delivered", window, re.I))
                results[addr.lower()] = _verdict(addr, " ".join(window.split())[:400], status, delayed=delayed)
            if results:
                break
    return list(results.values())


def read_bounces(messages: Iterable[Union[str, bytes]]) -> list[VerificationResult]:
    """Several bounces; the most definite verdict per address wins."""
    rank = {UNDELIVERABLE: 2, UNKNOWN: 1}
    best: dict[str, VerificationResult] = {}
    for raw in messages:
        for r in read_bounce(raw):
            k = r.email.lower()
            if k not in best or rank.get(r.result, 0) > rank.get(best[k].result, 0):
                best[k] = r
    return list(best.values())


def _verdict(addr: str, diag: str, status: str, delayed: bool = False) -> VerificationResult:
    code_m = _SMTP_CODE.search(diag)
    code = int(code_m.group(1)) if code_m else (550 if status.startswith("5") else 450 if status.startswith("4") else 0)
    msg = f"bounce: {diag or status}"[:300]
    if delayed or status.startswith("4") or 400 <= code < 500:
        return VerificationResult(email=addr, result=UNKNOWN, reason="bounce_delayed", smtp_code=code or None, smtp_message=msg,
                                  domain=addr.split("@")[1].lower(), normalized=addr)
    if code >= 500 or status.startswith("5"):
        result, reason = classify_rejection(code or 550, f"{status} {diag}")
        if result == UNDELIVERABLE:
            reason = "bounced_mailbox_not_found"
        else:
            reason = "bounced_" + reason  # rejected for another reason (spam filter, policy): the address may be fine
        return VerificationResult(email=addr, result=result, reason=reason, smtp_code=code or None, smtp_message=msg,
                                  domain=addr.split("@")[1].lower(), normalized=addr)
    return VerificationResult(email=addr, result=UNKNOWN, reason="bounce_unreadable", smtp_message=msg,
                              domain=addr.split("@")[1].lower(), normalized=addr)


def _flatten(raw: Union[str, bytes]) -> tuple[str, list[str]]:
    """Plain text of the whole message, plus each message/delivery-status block."""
    data = raw if isinstance(raw, bytes) else raw.encode("utf-8", errors="replace")
    head = data[:4000].decode("utf-8", errors="replace")
    if not re.search(r"^(From|Received|Content-Type|Return-Path|Message-ID):", head, re.I | re.M):
        return data.decode("utf-8", errors="replace"), []
    msg = email.message_from_bytes(data, policy=policy.default)
    texts, dsn = [], []
    for part in msg.walk():
        ctype = part.get_content_type()
        if ctype == "message/delivery-status":
            payload = part.get_payload()
            if isinstance(payload, list):  # parsed into header blocks
                blocks = [str(p) for p in payload]
            else:
                blocks = re.split(r"\n\s*\n", str(payload))
            dsn.extend(b for b in blocks if "Recipient" in b)
        elif ctype in ("text/plain", "text/html"):
            try:
                body = part.get_content()
            except (LookupError, ValueError):
                body = part.get_payload(decode=True) or b""
                body = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else str(body)
            if ctype == "text/html":
                body = re.sub(r"<[^>]+>", " ", body)
            texts.append(body)
    return "\n".join(texts) or data.decode("utf-8", errors="replace"), dsn


def _first(pattern: str, text: str):
    m = re.search(pattern, text, re.IGNORECASE)
    return m.group(1).strip() if m else None


def _is_system_address(addr: str) -> bool:
    local = addr.split("@")[0].lower()
    return local in ("mailer-daemon", "postmaster", "noreply", "no-reply") or "bounce" in local
