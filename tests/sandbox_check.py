"""End-to-end check of everything an agent touches, in whatever sandbox this runs in.

    python tests/sandbox_check.py            (openbounce installed: pip/uv/uvx)

Stdlib only. It reports what the environment allows (port 25, system DNS) and
asserts openbounce gives correct, fast answers either way. Exit 1 on any failure.
"""

from __future__ import annotations

import csv
import json
import os
import platform
import random
import socket
import string
import subprocess
import sys
import tempfile
import time

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{('  (' + detail + ')') if detail else ''}", flush=True)
    if not ok:
        FAILS.append(name)


def https_ok() -> bool:
    import urllib.request
    for url in ("https://cloudflare-dns.com/dns-query?name=gmail.com&type=MX", "https://1.1.1.1/dns-query?name=gmail.com&type=MX"):
        try:
            urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/dns-json"}), timeout=6).read()
            return True
        except Exception:
            continue
    return False


def env_report() -> tuple[bool, bool]:
    p25 = False
    try:
        info = socket.getaddrinfo("gmail-smtp-in.l.google.com", 25, socket.AF_INET, socket.SOCK_STREAM)
        with socket.create_connection(info[0][4][:2], timeout=5):
            p25 = True
    except OSError:
        pass
    sysdns = True
    try:
        import dns.resolver  # noqa: F401
        r = dns.resolver.Resolver()
        r.lifetime = 4
        r.resolve("gmail.com", "MX")
    except Exception:
        sysdns = False
    global ONLINE
    ONLINE = sysdns or https_ok()
    print(f"environment: {platform.system()} {platform.machine()} · Python {platform.python_version()} · "
          f"port 25 {'OPEN' if p25 else 'BLOCKED'} · system DNS {'ok' if sysdns else 'unavailable'} · "
          f"{'online' if ONLINE else 'OFFLINE'}" + (f" · proxy {os.environ.get('HTTPS_PROXY')}" if os.environ.get("HTTPS_PROXY") else ""), flush=True)
    return p25, sysdns


ONLINE = True


def run_cli(*args: str, stdin: bytes | None = None, timeout: float = 120) -> subprocess.CompletedProcess:
    exe = [sys.executable, "-m", "openbounce.cli"]
    return subprocess.run(exe + list(args), input=stdin, capture_output=True, timeout=timeout)


def mcp_session(messages: list[dict], timeout: float = 120) -> list[dict]:
    """Talk to `openbounce mcp` over stdio with raw JSON-RPC, exactly like an agent host does."""
    p = subprocess.Popen([sys.executable, "-m", "openbounce.cli", "mcp"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    replies = []
    try:
        for m in messages:
            p.stdin.write((json.dumps(m) + "\n").encode())
            p.stdin.flush()
            if "id" not in m:
                continue
            deadline = time.time() + timeout
            while time.time() < deadline:
                line = p.stdout.readline()
                if not line:
                    break
                msg = json.loads(line)
                if msg.get("id") == m["id"]:
                    replies.append(msg)
                    break
    finally:
        p.kill()
    return replies


def tool_result(reply: dict) -> dict:
    res = reply["result"]
    if res.get("structuredContent"):
        sc = res["structuredContent"]
        return sc.get("result", sc) if isinstance(sc.get("result"), dict) else sc
    return json.loads(res["content"][0]["text"])


def main() -> int:
    p25, _ = env_report()
    rnd = "zz" + "".join(random.choices(string.ascii_lowercase + string.digits, k=12))

    print("live checks:", flush=True)
    t = time.time()
    r = run_cli("check", "--json", "jane@gmail.con", "test@mailinator.com", f"x@{rnd}-nope.com", f"{rnd}@gmail.com")
    took = time.time() - t
    try:
        res = {x["email"]: x for x in json.loads(r.stdout)}
    except ValueError:
        check("check returns JSON", False, r.stderr.decode()[-300:])
        return 1
    check("throwaway inbox flagged (no network needed)", res["test@mailinator.com"]["reason"] == "disposable")
    check("typo suggestion given (no network needed)", res["jane@gmail.con"]["suggestion"] == "jane@gmail.com")
    g = res[f"{rnd}@gmail.com"]
    if not ONLINE:
        check("offline: nothing is called bad", all(x["result"] != "undeliverable" or x["reason"] == "invalid_syntax" for x in res.values()))
        check("offline: says DNS failed", g["reason"] in ("dns_error", "port_25_blocked"), g["reason"])
    else:
        check("typo domain is undeliverable", res["jane@gmail.con"]["result"] == "undeliverable")
        check("made-up domain is undeliverable", res[f"x@{rnd}-nope.com"]["reason"] == "no_mail_server",
              res[f"x@{rnd}-nope.com"]["reason"])
        if p25:
            check("port 25 open: fake Gmail mailbox caught", (g["result"], g["reason"]) == ("undeliverable", "mailbox_not_found"),
                  f"{g['result']}/{g['reason']}")
        else:
            check("port 25 blocked: reported, not called bad", (g["result"], g["reason"]) == ("unknown", "port_25_blocked"),
                  f"{g['result']}/{g['reason']}")
            check("port 25 blocked: user is told why", b"port 25" in r.stderr or "port 25" in (g.get("smtp_message") or ""))
    check("4 checks finish fast", took < 45, f"{took:.1f}s")

    print("bounce reader:", flush=True)
    bounce = (b"The following message to <scott.troy@skims.com> was undeliverable.\n"
              b"5.1.0 - Unknown address error 550-'5.4.1 Recipient address rejected: Access denied.\n")
    r = run_cli("bounce", "--json", stdin=bounce)
    try:
        b = json.loads(r.stdout)[0]
        check("bounce text -> undeliverable", (b["email"], b["result"]) == ("scott.troy@skims.com", "undeliverable"))
    except (ValueError, IndexError):
        check("bounce text -> undeliverable", False, r.stderr.decode()[-300:])

    print("csv:", flush=True)
    with tempfile.TemporaryDirectory() as d:
        src, out = os.path.join(d, "leads.csv"), os.path.join(d, "out.csv")
        with open(src, "w", newline="", encoding="utf-8") as fh:
            fh.write("email,name\njane@gmail.con,Jane\ntest@mailinator.com,Test\n")
        r = run_cli("csv", src, "-o", out, "--delay", "0")
        rows = list(csv.DictReader(open(out, encoding="utf-8"))) if os.path.exists(out) else []
        check("csv round trip", r.returncode == 0 and len(rows) == 2, r.stderr.decode()[-200:] if r.returncode else "")

    print("MCP over stdio (how agents connect):", flush=True)
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "sandbox-check", "version": "1"}}}
    msgs = [init, {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "verify_email", "arguments": {"email": "jane@gmail.con"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "read_bounce", "arguments": {"text": bounce.decode()}}}]
    try:
        replies = {m["id"]: m for m in mcp_session(msgs)}
        tools = {x["name"] for x in replies[2]["result"]["tools"]}
        check("MCP tools listed", tools == {"verify_email", "verify_emails", "read_bounce"}, ",".join(sorted(tools)))
        v = tool_result(replies[3])
        check("MCP verify_email works", v["suggestion"] == "jane@gmail.com" and (v["result"] == "undeliverable" or not ONLINE))
        rb = tool_result(replies[4])
        check("MCP read_bounce works", rb["results"][0]["result"] == "undeliverable")
    except Exception as exc:  # report, don't crash
        check("MCP session", False, f"{type(exc).__name__}: {exc}")

    print(f"\n{'ALL PASSED' if not FAILS else str(len(FAILS)) + ' FAILED: ' + ', '.join(FAILS)}", flush=True)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
