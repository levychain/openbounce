"""Offline tests: DNS and SMTP are faked, so these never touch the network."""

from __future__ import annotations

import json
import threading
import urllib.request

import dns.exception
import dns.resolver
import pytest

import openbounce.verifier as v

REAL_RESOLVE_TARGET = v.Verifier._resolve_target
from openbounce import Settings, Verifier, verify_many
from openbounce.http_api import make_handler


# --- fakes -------------------------------------------------------------------


class FakeMX:
    def __init__(self, pref, host):
        self.preference, self.exchange = pref, host + "."


# domain -> list of (pref, host) | "nxdomain" | "noanswer"
DNS = {
    "good.test": [(10, "mx1.good.test"), (20, "mx2.good.test")],
    "catchall.test": [(10, "mx.catchall.test")],
    "blocked.test": [(10, "mx.blocked.test")],
    "grey.test": [(10, "mx.grey.test")],
    "down.test": [(10, "mx1.down.test"), (20, "mx2.down.test")],
    "nullmx.test": [(0, "")],
    "rdns.test": [(10, "mx.rdns.test")],
    "picky.test": [(10, "mx.picky.test")],
    "nope.test": "nxdomain",
    "servfail.test": "servfail",
    "noanswer-timeout.test": "noanswer",
    "custom.test": [(10, "mx.custom.test")],
    "xn--mller-kva.de": [(10, "mx1.good.test")],
    "mailinator.com": [(10, "mx.mailinator.test")],
}

# host -> behaviour
MAILBOXES = {
    "mx1.good.test": {"alice@good.test", "info@good.test"},
    "mx.mailinator.test": {"x@mailinator.com"},
}


class FakeResolver:
    lifetime = 0

    def resolve(self, domain, rtype):
        entry = DNS.get(domain, "nxdomain")
        if entry == "nxdomain":
            raise dns.resolver.NXDOMAIN()
        if entry == "servfail":
            raise dns.resolver.NoNameservers()
        if entry == "noanswer":
            if rtype == "MX":
                raise dns.resolver.NoAnswer()
            raise dns.exception.Timeout()
        if rtype != "MX":
            raise dns.resolver.NoAnswer()
        return [FakeMX(p, h) for p, h in entry]


class FakeSMTP:
    sessions: list[str] = []

    def __init__(self, timeout=None, local_hostname=None):
        self.host = None

    def connect(self, host, port):
        FakeSMTP.sessions.append(host)
        if host.endswith("down.test"):
            raise ConnectionRefusedError()
        self.host = host
        return 220, b"ready"

    def ehlo_or_helo_if_needed(self):
        pass

    def has_extn(self, name):
        return False

    def mail(self, sender):
        if self.host == "mx.rdns.test":
            return 550, b"5.7.25 Forward-confirmed reverse DNS failed"
        return 250, b"ok"

    # host -> (code, message) for the first RCPT; custom per-test replies
    replies: dict = {}
    probe_reply = None

    def rcpt(self, addr):
        h = self.host
        if h == "mx.custom.test":
            if addr.startswith("probe:") or len(addr.split("@")[0]) == 24:
                return FakeSMTP.probe_reply
            return FakeSMTP.replies["rcpt"]
        if h == "mx.catchall.test":
            return 250, b"ok"
        if h == "mx.blocked.test":
            return 554, b"5.7.1 Service unavailable; client host blocked using Spamhaus"
        if h == "mx.picky.test":
            return 554, b"5.7.1 <>: Sender address rejected: Access denied"
        if h == "mx.grey.test" and addr.lower() not in MAILBOXES.get(h, set()):
            return 451, b"4.7.1 Greylisted, try again later"
        if addr.lower() in MAILBOXES.get(h, set()):
            return 250, b"2.1.5 ok"
        return 550, b"5.1.1 The email account that you tried to reach does not exist"

    def quit(self):
        pass

    def close(self):
        pass


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    monkeypatch.setattr(v.dns.resolver, "Resolver", FakeResolver)
    monkeypatch.setattr(v.smtplib, "SMTP", FakeSMTP)
    # Fake MX hosts don't resolve; connect "to the hostname" instead.
    monkeypatch.setattr(v.Verifier, "_resolve_target", lambda self, host: [host])
    monkeypatch.setattr(v.Verifier, "smtp_reachable", lambda self: True)
    monkeypatch.setattr(v, "mx_over_https", lambda domain, timeout=10.0: None)  # offline: DoH fails too
    FakeSMTP.sessions = []
    FakeSMTP.replies = {}
    FakeSMTP.probe_reply = None


@pytest.fixture
def verifier():
    return Verifier(Settings(helo_name="test.local", from_address="", timeout=1))


# --- tests -------------------------------------------------------------------


@pytest.mark.parametrize("email", ["plainaddress", "a@b", "a@@b.com", "a b@c.com", "@x.com", "x@.com", "a..b@c.com"])
def test_bad_syntax(verifier, email):
    r = verifier.verify(email)
    assert (r.result, r.reason) == ("undeliverable", "invalid_syntax")


def test_deliverable(verifier):
    r = verifier.verify("Alice@Good.test")
    assert (r.result, r.reason) == ("deliverable", "mailbox_exists")
    assert r.normalized == "Alice@good.test"
    assert r.mx_host == "mx1.good.test"
    assert r.accept_all is False


def test_mailbox_not_found(verifier):
    r = verifier.verify("bob@good.test")
    assert (r.result, r.reason) == ("undeliverable", "mailbox_not_found")
    assert r.smtp_code == 550


def test_accept_all_is_risky(verifier):
    r = verifier.verify("anyone@catchall.test")
    assert (r.result, r.reason) == ("risky", "accept_all")
    assert r.accept_all is True


def test_policy_block_is_unknown_not_undeliverable(verifier):
    r = verifier.verify("someone@blocked.test")
    assert (r.result, r.reason) == ("unknown", "ip_blocklisted")


def test_sender_rejection_explains_why(verifier):
    r = verifier.verify("someone@rdns.test")
    assert (r.result, r.reason) == ("unknown", "reverse_dns_required")
    assert r.smtp_code == 550 and "reverse DNS" in r.smtp_message


def test_sender_rejected_at_rcpt_is_not_a_missing_mailbox(verifier):
    r = verifier.verify("someone@picky.test")
    assert (r.result, r.reason) == ("unknown", "sender_rejected")


def test_greylisting_is_unknown(verifier):
    r = verifier.verify("someone@grey.test")
    assert (r.result, r.reason) == ("unknown", "greylisted_or_temporary")


def test_unreachable_tries_backup_mx(verifier):
    r = verifier.verify("x@down.test")
    assert r.result == "unknown"
    assert r.reason == "connection_refused"
    assert FakeSMTP.sessions == ["mx1.down.test", "mx2.down.test"]


def test_no_domain(verifier):
    r = verifier.verify("x@nope.test")
    assert (r.result, r.reason) == ("undeliverable", "no_mail_server")


def test_null_mx(verifier):
    r = verifier.verify("x@nullmx.test")
    assert (r.result, r.reason) == ("undeliverable", "no_mail_server")


def test_disposable_is_risky_even_when_mailbox_exists(verifier):
    r = verifier.verify("x@mailinator.com")
    assert (r.result, r.reason) == ("risky", "disposable")
    assert r.disposable


def test_flags(verifier):
    r = verifier.verify("info@good.test")
    assert r.role and r.result == "deliverable"
    assert verifier.verify("jane@gmial.com").suggestion == "jane@gmail.com"
    assert verifier.verify("jane@gmail.com").free


def test_no_smtp_mode():
    r = Verifier(Settings(check_smtp=False)).verify("alice@good.test")
    assert r.result == "unknown" and r.reason == "domain_accepts_mail"
    assert FakeSMTP.sessions == []


def test_catch_all_cached_per_domain(verifier):
    verifier.verify("a@catchall.test")
    verifier.verify("b@catchall.test")
    assert verifier._catch_all_cache.get("mx.catchall.test|catchall.test", 60) is True


def test_verify_many_dedupes_and_keeps_order(verifier):
    emails = ["bob@good.test", "alice@good.test", "ALICE@good.test", "x@nope.test", "  "]
    results = verify_many(emails, verifier=verifier, workers=3, domain_delay=0)
    assert [r.email for r in results] == ["bob@good.test", "alice@good.test", "x@nope.test"]
    assert [r.result for r in results] == ["undeliverable", "deliverable", "undeliverable"]


def test_http_api(verifier):
    from http.server import ThreadingHTTPServer

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(verifier, "secret"))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        assert json.load(urllib.request.urlopen(base + "/health"))["ok"]

        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(base + "/verify?email=alice@good.test")
        assert err.value.code == 401

        req = urllib.request.Request(base + "/verify?email=alice@good.test", headers={"Authorization": "Bearer secret"})
        assert json.load(urllib.request.urlopen(req))["result"] == "deliverable"

        body = json.dumps({"emails": ["alice@good.test", "bob@good.test"]}).encode()
        req = urllib.request.Request(base + "/verify", data=body, headers={"X-API-Key": "secret", "Content-Type": "application/json"})
        results = json.load(urllib.request.urlopen(req))["results"]
        assert [r["result"] for r in results] == ["deliverable", "undeliverable"]
    finally:
        httpd.shutdown()


def test_mcp_tools_registered():
    import asyncio

    from openbounce.mcp_server import build_server

    tools = asyncio.run(build_server().list_tools())
    assert {t.name for t in tools} == {"verify_email", "verify_emails", "read_bounce"}


# --- regressions from the pre-launch review ----------------------------------

from openbounce import lists
from openbounce.verifier import classify_rejection


@pytest.mark.parametrize(
    "code,msg,expected",
    [
        # Must NOT be called undeliverable: these are about us, policy, or protocol.
        (504, "5.5.2 <localhost>: Helo command rejected: need fully-qualified hostname", ("unknown", "protocol_error")),
        (550, "5.7.1 <jane@corp.test>: Recipient address rejected: Mail appeared to be SPAM or forged", ("unknown", "blocked_by_server")),
        (554, "5.7.1 Service unavailable; Client host [185.1.1.52] blocked using zen.spamhaus.org", ("unknown", "ip_blocklisted")),
        (550, "5.7.1 Reverse DNS record not found for your IP", ("unknown", "reverse_dns_required")),
        (550, "Administrative prohibition", ("unknown", "blocked_by_server")),
        (550, "SPF check failed for HELO localhost", ("unknown", "helo_rejected")),
        (530, "5.7.0 Authentication required", ("unknown", "protocol_error")),
        (503, "5.5.1 Bad sequence of commands", ("unknown", "protocol_error")),
        (550, "5.7.606 Access denied, banned sending IP [1.2.3.4]. sender.office.com", ("unknown", "ip_blocklisted")),
        (550, "Something we have never seen before", ("unknown", "rejected_unclear")),
        # Must be undeliverable: the mailbox really doesn't exist.
        (550, "5.1.1 The email account that you tried to reach does not exist", ("undeliverable", "mailbox_not_found")),
        (550, "5.1.1 <bob@x.test>: Recipient address rejected: User unknown in virtual mailbox table", ("undeliverable", "mailbox_not_found")),
        (550, "5.4.1 Recipient address rejected: Access denied. AS(201806281)", ("undeliverable", "mailbox_not_found")),
        (550, "5.5.0 Requested action not taken: mailbox unavailable", ("undeliverable", "mailbox_not_found")),
        (550, "Unrouteable address", ("undeliverable", "mailbox_not_found")),
    ],
)
def test_classify_rejection(code, msg, expected):
    assert classify_rejection(code, msg) == expected


def test_unclear_rejection_is_unknown_end_to_end(verifier):
    FakeSMTP.replies["rcpt"] = (504, b"5.5.2 <localhost>: Helo command rejected: need fully-qualified hostname")
    r = verifier.verify("jane@custom.test")
    assert r.result == "unknown"


def test_dns_servfail_is_unknown_and_not_cached(verifier):
    r = verifier.verify("x@servfail.test")
    assert (r.result, r.reason) == ("unknown", "dns_error")
    assert verifier._mx_cache.get("servfail.test", 60) is None


def test_a_record_timeout_after_no_mx_is_unknown(verifier):
    r = verifier.verify("x@noanswer-timeout.test")
    assert (r.result, r.reason) == ("unknown", "dns_error")


def test_catch_all_probe_with_non_mailbox_rejection_is_not_trusted(verifier):
    FakeSMTP.replies["rcpt"] = (250, b"ok")
    FakeSMTP.probe_reply = (550, b"5.5.3 Bounce messages must have only one recipient")
    r = verifier.verify("anyone@custom.test")
    assert r.accept_all is None
    assert verifier._catch_all_cache.get("mx.custom.test|custom.test", 60) is None


def test_idn_domain_is_valid(verifier):
    r = verifier.verify("alice@müller.de")
    assert r.reason != "invalid_syntax"
    assert r.domain == "xn--mller-kva.de"


def test_private_mx_is_refused():
    real = Verifier(Settings(helo_name="t.test", timeout=1, allow_private_mx=False))
    for host in ("localhost", "127.0.0.1", "10.0.0.5", "169.254.1.1"):
        with pytest.raises(v._Retryable) as err:
            REAL_RESOLVE_TARGET(real, host)
        assert err.value.reason == "private_mx_blocked"
    allowed = Verifier(Settings(helo_name="t.test", timeout=1, allow_private_mx=True))
    assert REAL_RESOLVE_TARGET(allowed, "127.0.0.1") == ["127.0.0.1"]


def test_port25_fail_fast(verifier, monkeypatch):
    verifier.settings.port25_fail_fast = 2
    for i in range(2):
        verifier.verify(f"x{i}@down.test")
    before = len(FakeSMTP.sessions)
    r = verifier.verify("y@good.test")
    assert r.reason == "port_25_blocked" or len(FakeSMTP.sessions) == before + 1


def test_tarpit_is_cut_off_by_session_deadline(monkeypatch):
    import time as _t

    class Tarpit(FakeSMTP):
        def connect(self, host, port):
            self.sock = None
            return 220, b"ready"

        def ehlo_or_helo_if_needed(self):
            _t.sleep(3)  # stands in for a server dripping continuation lines
            raise v.smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

    monkeypatch.setattr(v.smtplib, "SMTP", Tarpit)
    slow = Verifier(Settings(helo_name="t.test", timeout=1, session_timeout=1))
    r = slow.verify("x@custom.test")
    assert (r.result, r.reason) == ("unknown", "timeout")


def test_suggestions_skip_real_domains():
    for d in ["yahoo.com.br", "yahoo.ca", "hotmail.com.br", "outlook.com.au", "ge.com", "meta.com", "gm.com", "aon.com", "cloud.com", "email.com"]:
        assert lists.suggest("x", d) is None, d
    assert lists.suggest("x", "gmail.con") == "x@gmail.com"
    assert lists.suggest("x", "gmial.com") == "x@gmail.com"
    assert lists.suggest("x", "hotmial.com") == "x@hotmail.com"


def test_suggestion_cleared_when_deliverable(verifier):
    r = verifier.verify("alice@good.test")
    assert r.result == "deliverable" and r.suggestion is None


# --- HTTP API and CSV hardening -------------------------------------------------

import csv as _csv
import socket as _socket

from openbounce import cli
from openbounce.http_api import serve


def _api(verifier, key=None):
    from http.server import ThreadingHTTPServer

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(verifier, key))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def test_api_plus_address_survives_query_string(verifier):
    httpd, base = _api(verifier)
    try:
        r = json.load(urllib.request.urlopen(base + "/verify?email=alice+news@good.test"))
        assert r["normalized"] == "alice+news@good.test"
        assert r["reason"] != "invalid_syntax"
    finally:
        httpd.shutdown()


def test_api_bad_input_gets_400_not_a_dropped_connection(verifier):
    httpd, base = _api(verifier)
    port = httpd.server_address[1]
    try:
        for raw in (
            b"POST /verify HTTP/1.1\r\nHost: x\r\nContent-Length: abc\r\n\r\n",
            b"POST /verify HTTP/1.1\r\nHost: x\r\nContent-Length: 3\r\n\r\n\xff\xfe\xfd",
            b"POST /verify HTTP/1.1\r\nHost: x\r\nContent-Length: 20000\r\n\r\n" + b"[" * 20000,
        ):
            s = _socket.create_connection(("127.0.0.1", port), timeout=5)
            s.sendall(raw)
            reply = s.recv(200)
            s.close()
            assert reply.startswith(b"HTTP/1.0 400") or reply.startswith(b"HTTP/1.1 400"), reply
    finally:
        httpd.shutdown()


def test_api_refuses_public_bind_without_key(monkeypatch):
    monkeypatch.delenv("OPENBOUNCE_API_KEY", raising=False)
    with pytest.raises(SystemExit) as err:
        serve("0.0.0.0", 0)
    assert "OPENBOUNCE_API_KEY" in str(err.value)


def _write(path, text, encoding="utf-8"):
    path.write_bytes(text.encode(encoding))
    return str(path)


def test_csv_refuses_to_overwrite_input(tmp_path):
    f = _write(tmp_path / "list.csv", "email\nalice@good.test\n")
    assert cli.main(["csv", f, "-o", f, "--delay", "0"]) == 2


def test_csv_reads_excel_cp1252(tmp_path):
    f = _write(tmp_path / "list.csv", "email,name\nalice@good.test,Zoë Müller\n", "cp1252")
    out = tmp_path / "out.csv"
    assert cli.main(["csv", f, "-o", str(out), "--delay", "0"]) == 0
    rows = list(_csv.DictReader(open(out)))
    assert rows[0]["result"] == "deliverable"


def test_csv_reads_utf16(tmp_path):
    f = _write(tmp_path / "list.csv", "﻿email\nalice@good.test\n", "utf-16-le")
    out = tmp_path / "out.csv"
    assert cli.main(["csv", f, "-o", str(out), "--delay", "0"]) == 0


def test_csv_existing_non_results_file_is_a_clear_error(tmp_path):
    f = _write(tmp_path / "list.csv", "email\nalice@good.test\n")
    other = _write(tmp_path / "other.csv", "name\nbob\n")
    assert cli.main(["csv", f, "-o", other, "--delay", "0"]) == 2


def test_csv_retry_unknown_rechecks_only_unknowns(tmp_path):
    f = _write(tmp_path / "list.csv", "email\nalice@good.test\nx@grey.test\n")
    out = tmp_path / "out.csv"
    cli.main(["csv", f, "-o", str(out), "--delay", "0"])
    first = {r["email"]: r["result"] for r in _csv.DictReader(open(out))}
    assert first == {"alice@good.test": "deliverable", "x@grey.test": "unknown"}
    MAILBOXES["mx.grey.test"] = {"x@grey.test"}
    try:
        FakeSMTP.sessions = []
        cli.main(["csv", f, "-o", str(out), "--delay", "0", "--retry-unknown"])
    finally:
        MAILBOXES.pop("mx.grey.test")
    rows = list(_csv.DictReader(open(out)))
    assert len(rows) == 2
    assert FakeSMTP.sessions == ["mx.grey.test"]  # alice wasn't checked again


def test_csv_neutralises_formula_text(tmp_path, monkeypatch):
    FakeSMTP.replies["rcpt"] = (550, b"=HYPERLINK(\"http://evil\") user unknown")
    f = _write(tmp_path / "list.csv", "email\nbob@custom.test\n")
    out = tmp_path / "out.csv"
    cli.main(["csv", f, "-o", str(out), "--delay", "0"])
    row = next(_csv.DictReader(open(out)))
    assert not row["smtp_message"].startswith("=")


def test_check_warns_when_port25_blocked(capsys):
    assert cli.main(["check", "--json", "x@down.test"]) == 1
    assert "port 25 looks blocked" in capsys.readouterr().err


def test_check_does_not_warn_when_servers_answer(capsys):
    cli.main(["check", "--json", "alice@good.test", "x@down.test"])
    assert "port 25" not in capsys.readouterr().err


# --- hosted server (JSON + remote MCP) and client mode ------------------------------------

def _hosted(**kw):
    from starlette.testclient import TestClient
    from openbounce.server import build_app
    v = Verifier(Settings(helo_name="t.test", from_address="", timeout=1))
    return TestClient(build_app(verifier=v, **kw))


def test_hosted_guide_and_key():
    with _hosted(api_key="k") as c:
        assert "verify_email" in c.get("/").text
        assert c.get("/verify", params={"email": "alice@good.test"}).status_code == 401
        r = c.get("/verify", params={"email": "alice@good.test", "key": "k"}).json()
        assert r["result"] == "deliverable"
        r = c.post("/verify", json={"emails": ["alice@good.test", "bob@good.test"]}, headers={"Authorization": "Bearer k"}).json()
        assert [x["result"] for x in r["results"]] == ["deliverable", "undeliverable"]


def test_hosted_public_limit():
    with _hosted(public_limit=2) as c:
        assert c.get("/verify", params={"email": "alice@good.test"}).status_code == 200
        assert c.post("/verify", json={"emails": ["a@good.test", "b@good.test"]}).status_code == 429


def test_hosted_remote_mcp():
    with _hosted(api_key="k") as c:
        hdr = {"Authorization": "Bearer k", "Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        assert c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers={**hdr, "Authorization": ""}).status_code == 401
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
        assert c.post("/mcp", json=init, headers=hdr).status_code == 200
        r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers={**hdr, "mcp-protocol-version": "2025-06-18"})
        assert {t["name"] for t in r.json()["result"]["tools"]} == {"verify_email", "verify_emails", "read_bounce"}


def test_client_mode_uses_hosted_server(monkeypatch):
    from openbounce import client
    with _hosted(api_key="k") as c:
        class Resp:
            def __init__(self, r): self.r = r
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def read(self): return self.r.content
        def fake_urlopen(req, timeout=None):
            r = c.post(req.full_url.replace("http://hosted", ""), content=req.data,
                       headers={k: v for k, v in req.header_items()})
            if r.status_code >= 400:
                raise client.urllib.error.HTTPError(req.full_url, r.status_code, "", {}, None)
            return Resp(r)
        monkeypatch.setattr(client.urllib.request, "urlopen", fake_urlopen)
        monkeypatch.setattr(client.json, "load", lambda resp: json.loads(resp.read()))
        assert client.RemoteVerifier("http://hosted", "k").verify("alice@good.test").result == "deliverable"
        bad = client.RemoteVerifier("http://hosted", "wrong").verify("alice@good.test")
        assert (bad.result, bad.reason) == ("unknown", "api_unauthorized")


def test_gateway_label():
    assert v.gateway_for("mx1.hc6789-23.iphmx.com").startswith("Cisco")
    assert v.gateway_for("mx0a-001.pphosted.com") == "Proofpoint"
    assert v.gateway_for("gmail-smtp-in.l.google.com") is None


def test_gateway_domain_checked_at_microsoft_backend(verifier, monkeypatch):
    # gateway (IronPort) accepts everything; the Microsoft 365 tenant behind it knows the real mailboxes
    DNS["gw.test"] = [(10, "mx1.x.iphmx.com")]
    MAILBOXES["gw-test.mail.protection.outlook.com"] = {"real@gw.test"}
    orig = FakeSMTP.rcpt
    def rcpt(self, addr):
        if self.host == "mx1.x.iphmx.com":
            return 250, b"recipient ok"
        if self.host == "gw-test.mail.protection.outlook.com":
            if addr.lower() in MAILBOXES[self.host]:
                return 250, b"2.1.5 Recipient OK"
            return 550, b"5.4.1 Recipient address rejected: Access denied. AS(201806281)"
        return orig(self, addr)
    monkeypatch.setattr(FakeSMTP, "rcpt", rcpt)
    monkeypatch.setattr(v, "microsoft_backend", lambda d: "gw-test.mail.protection.outlook.com" if d == "gw.test" else None)
    try:
        r = verifier.verify("real@gw.test")
        assert (r.result, r.reason, r.gateway) == ("deliverable", "mailbox_exists", "Cisco Secure Email (IronPort)")
        r = verifier.verify("fake.person@gw.test")
        assert (r.result, r.reason) == ("undeliverable", "mailbox_not_found")
        assert r.mx_host == "gw-test.mail.protection.outlook.com"
    finally:
        DNS.pop("gw.test"); MAILBOXES.pop("gw-test.mail.protection.outlook.com")


def test_gateway_backend_blocked_keeps_risky(verifier, monkeypatch):
    DNS["gw2.test"] = [(10, "mx1.x.iphmx.com")]
    orig = FakeSMTP.rcpt
    def rcpt(self, addr):
        if self.host == "mx1.x.iphmx.com":
            return 250, b"recipient ok"
        if self.host == "gw2-test.mail.protection.outlook.com":
            return 550, b"5.7.1 Service unavailable, Client host [1.2.3.4] blocked using Spamhaus"
        return orig(self, addr)
    monkeypatch.setattr(FakeSMTP, "rcpt", rcpt)
    monkeypatch.setattr(v, "microsoft_backend", lambda d: "gw2-test.mail.protection.outlook.com")
    try:
        r = verifier.verify("anyone@gw2.test")
        assert (r.result, r.reason) == ("risky", "gateway_accepts_all")
        assert "Spamhaus" in r.smtp_message
    finally:
        DNS.pop("gw2.test")


# --- sandbox edge cases -------------------------------------------------------------------

def test_port25_blocked_skips_mailbox_but_keeps_dns_answers(verifier, monkeypatch):
    monkeypatch.setattr(v.Verifier, "smtp_reachable", lambda self: False)
    r = verifier.verify("alice@good.test")
    assert (r.result, r.reason) == ("unknown", "port_25_blocked")
    assert "port 25" in r.smtp_message
    assert FakeSMTP.sessions == []                      # no timeouts spent
    assert verifier.verify("x@nope.test").result == "undeliverable"   # dead domain still caught
    assert verifier.verify("x@mailinator.com").reason == "disposable"  # throwaway still caught
    assert verifier.verify("jane@gmail.con").suggestion == "jane@gmail.com"


def test_dns_over_https_rescues_blocked_resolver(verifier, monkeypatch):
    monkeypatch.setattr(v, "mx_over_https", lambda domain, timeout=10.0: ["mx1.good.test"] if domain == "servfail.test" else None)
    MAILBOXES["mx1.good.test"].add("bob@servfail.test")
    try:
        r = verifier.verify("bob@servfail.test")
        assert r.result == "deliverable" and r.mx_host == "mx1.good.test"
    finally:
        MAILBOXES["mx1.good.test"].discard("bob@servfail.test")


def test_tries_next_address_when_first_is_dead(monkeypatch):
    calls = []
    class S:
        def connect(self, target, port):
            calls.append(target)
            if target == "2001:db8::1":
                raise OSError(101, "Network is unreachable")
            return 220, b"ok"
        def close(self): pass
    assert v._connect_any(S(), ["2001:db8::1", "192.0.2.10"], 25) == (220, b"ok")
    assert calls == ["2001:db8::1", "192.0.2.10"]


# --- bounce reader ---------------------------------------------------------------------------

from openbounce.bounce import read_bounce, read_bounces

SKIMS_BOUNCE = """The following message to <scott.troy@skims.com> was undeliverable.
The reason for the problem:
5.1.0 - Unknown address error 550-'5.4.1 Recipient address rejected: Access denied. For more information see https://aka.ms/EXOSmtpErrors'"""


def test_bounce_from_screenshot_text():
    [r] = read_bounce(SKIMS_BOUNCE)
    assert (r.email, r.result, r.reason) == ("scott.troy@skims.com", "undeliverable", "bounced_mailbox_not_found")


def test_bounce_spam_block_is_not_a_dead_address():
    [r] = read_bounce("Delivery has failed to these recipients or groups:\njane@corp.test\n"
                      "Remote server returned '550 5.7.1 Message rejected as spam by Content Filtering.'")
    assert r.result == "unknown"


def test_bounce_rfc3464_dsn_with_delay():
    raw = (b"From: MAILER-DAEMON@mx.example.com\nContent-Type: multipart/report; report-type=delivery-status; boundary=B\n\n"
           b"--B\nContent-Type: text/plain\n\nsorry\n\n--B\nContent-Type: message/delivery-status\n\nReporting-MTA: dns; mx\n\n"
           b"Final-Recipient: rfc822; bob@example.net\nAction: failed\nStatus: 5.1.1\nDiagnostic-Code: smtp; 550 5.1.1 User unknown\n\n"
           b"Final-Recipient: rfc822; carol@example.net\nAction: delayed\nStatus: 4.4.1\nDiagnostic-Code: smtp; 451 4.4.1 timed out\n\n--B--\n")
    got = {r.email: (r.result, r.reason) for r in read_bounce(raw)}
    assert got == {"bob@example.net": ("undeliverable", "bounced_mailbox_not_found"),
                   "carol@example.net": ("unknown", "bounce_delayed")}


def test_bounce_cli_reads_stdin(monkeypatch, capsys):
    import io
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(SKIMS_BOUNCE.encode())))
    assert cli.main(["bounce", "--json"]) == 0
    assert '"bounced_mailbox_not_found"' in capsys.readouterr().out


def test_mcp_has_read_bounce_tool():
    import asyncio
    from openbounce.mcp_server import build_server
    names = {t.name for t in asyncio.run(build_server(Verifier(Settings())).list_tools())}
    assert names == {"verify_email", "verify_emails", "read_bounce"}


def test_unicode_local_part_is_unknown_not_invalid(verifier):
    r = verifier.verify("josé@good.test")
    assert (r.result, r.reason) == ("unknown", "unicode_local_part")
    assert verifier.verify("a b@good.test").reason == "invalid_syntax"
