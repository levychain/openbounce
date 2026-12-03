"""Client mode: run checks through a hosted openbounce server.

Agents in sandboxes (Grok, ChatGPT, Claude on the web, cloud coding agents)
usually can't open outbound port 25, so local checks all come back "unknown".
Point them at a server that can:

    OPENBOUNCE_API_URL=https://verify.example.com  OPENBOUNCE_API_KEY=...  openbounce check a@b.com

Everything else (the CLI, csv, the MCP server) works the same.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import fields
from typing import Optional

from .verifier import UNKNOWN, VerificationResult

_FIELDS = {f.name for f in fields(VerificationResult)}


class RemoteVerifier:
    """Same interface as Verifier.verify(), backed by a hosted openbounce server."""

    def __init__(self, base_url: str, api_key: Optional[str] = None, timeout: float = 60.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def verify(self, email: str) -> VerificationResult:
        body = json.dumps({"email": email}).encode()
        req = urllib.request.Request(self.base_url + "/verify", data=body, method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "openbounce-client"})
        if self.api_key:
            req.add_header("Authorization", f"Bearer {self.api_key}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.load(resp)
        except urllib.error.HTTPError as exc:
            reason = {401: "api_unauthorized", 429: "api_rate_limited"}.get(exc.code, "api_error")
            return VerificationResult(email=email, result=UNKNOWN, reason=reason, smtp_message=f"HTTP {exc.code}")
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            return VerificationResult(email=email, result=UNKNOWN, reason="api_unreachable", smtp_message=str(exc)[:200])
        return VerificationResult(**{k: v for k, v in data.items() if k in _FIELDS})


def remote_from_env() -> Optional[RemoteVerifier]:
    url = os.environ.get("OPENBOUNCE_API_URL", "").strip()
    if not url:
        return None
    return RemoteVerifier(url, os.environ.get("OPENBOUNCE_API_KEY") or None)
