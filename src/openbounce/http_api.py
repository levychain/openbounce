"""A small JSON HTTP API with no extra dependencies.

    GET  /health
    GET  /verify?email=someone@example.com
    POST /verify        {"email": "..."}  or  {"emails": ["...", ...]}

Requests need `Authorization: Bearer <key>` (or `X-API-Key: <key>`) when
OPENBOUNCE_API_KEY is set. Binding to anything other than localhost without a
key is refused unless you pass --insecure.
"""

from __future__ import annotations

import hmac
import json
import os
import socket
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import __version__
from .batch import verify_many
from .verifier import Verifier

MAX_BATCH = int(os.environ.get("OPENBOUNCE_MAX_BATCH", "100"))
MAX_BODY = 1_000_000
MAX_CONNECTIONS = int(os.environ.get("OPENBOUNCE_MAX_CONNECTIONS", "64"))
LOOPBACK = ("127.0.0.1", "localhost", "::1")


def make_handler(verifier: Verifier, api_key: str | None):
    slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

    class Handler(BaseHTTPRequestHandler):
        server_version = f"openbounce/{__version__}"
        timeout = 15  # drop clients that connect and say nothing

        def log_message(self, fmt, *args):  # no addresses in logs
            pass

        def handle(self):
            if not slots.acquire(blocking=False):
                try:
                    self.wfile.write(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                except OSError:
                    pass
                return
            try:
                super().handle()
            finally:
                slots.release()

        def _send(self, status: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self) -> bool:
            if not api_key:
                return True
            given = self.headers.get("X-API-Key") or ""
            auth = self.headers.get("Authorization") or ""
            if auth.lower().startswith("bearer "):
                given = auth[7:].strip()
            return hmac.compare_digest(given.encode(), api_key.encode())

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/health":
                return self._send(200, {"ok": True, "version": __version__})
            if url.path != "/verify":
                return self._send(404, {"error": "not_found"})
            if not self._authorized():
                return self._send(401, {"error": "unauthorized"})
            email = (parse_qs(url.query).get("email") or [""])[0]
            # parse_qs turns an unencoded "+" into a space; addresses never contain spaces.
            email = email.replace(" ", "+")
            if not email:
                return self._send(400, {"error": "missing ?email="})
            return self._send(200, verifier.verify(email).to_dict())

        def do_POST(self):
            if urlparse(self.path).path != "/verify":
                return self._send(404, {"error": "not_found"})
            if not self._authorized():
                return self._send(401, {"error": "unauthorized"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._send(400, {"error": "bad Content-Length"})
            if length <= 0 or length > MAX_BODY:
                return self._send(400, {"error": "body missing or too large"})
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError, RecursionError):
                return self._send(400, {"error": "invalid JSON"})
            if isinstance(body, dict) and isinstance(body.get("email"), str):
                return self._send(200, verifier.verify(body["email"]).to_dict())
            emails = body.get("emails") if isinstance(body, dict) else None
            if not isinstance(emails, list) or not all(isinstance(e, str) for e in emails):
                return self._send(400, {"error": 'send {"email": "..."} or {"emails": [...]}'})
            if len(emails) > MAX_BATCH:
                return self._send(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": f"max {MAX_BATCH} emails per request"})
            results = [r.to_dict() for r in verify_many(emails, verifier=verifier)]
            return self._send(200, {"results": results})

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True


class _Server6(_Server):
    address_family = socket.AF_INET6


def serve(host: str = "127.0.0.1", port: int = 8025, insecure: bool = False) -> None:
    api_key = os.environ.get("OPENBOUNCE_API_KEY") or None
    if host not in LOOPBACK and not api_key and not insecure:
        raise SystemExit(
            f"Refusing to listen on {host} without OPENBOUNCE_API_KEY: anyone who finds it could\n"
            "use your server's IP to probe mail servers. Set a key, e.g.\n"
            "  OPENBOUNCE_API_KEY=$(openssl rand -hex 24) openbounce serve --host 0.0.0.0\n"
            "or pass --insecure if it's on a private network you control."
        )
    server_cls = _Server6 if ":" in host else _Server
    httpd = server_cls((host, port), make_handler(Verifier(), api_key))
    print(f"openbounce API on http://{host}:{port}  (GET /verify?email=...)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
