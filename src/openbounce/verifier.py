"""Core email verification.

A check runs in this order and stops at the first definitive answer:

1. Syntax          - is it shaped like an email address?
2. DNS             - does the domain accept mail (MX, or A/AAAA fallback, no null MX)?
3. SMTP mailbox    - connect to the mail server and ask RCPT TO for the address.
                     Nothing is ever sent: the session ends before DATA.
4. Catch-all probe - ask the same server about a random address on the domain.
                     If that is accepted too, the domain accepts everything and
                     a "yes" for the real address means nothing.

Plus flags that don't need the network: disposable domain, role address
(info@, support@), free provider, and a typo suggestion (gmail.con -> gmail.com).

The one rule this module is built around: an address is only ever called
`undeliverable` when DNS or the mail server clearly said so. Anything
ambiguous (blocks, policy, protocol errors, DNS failures) is `unknown`.
"""

from __future__ import annotations

import ipaddress
import os
import random
import re
import smtplib
import socket
import ssl
import string
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Optional

import json
import urllib.parse
import urllib.request

try:  # optional: without it (or when the system resolver is blocked) DNS goes over HTTPS
    import dns.exception
    import dns.resolver
except ImportError:  # pragma: no cover
    dns = None

from . import lists

# --- Result vocabulary -------------------------------------------------------

DELIVERABLE = "deliverable"      # the mail server confirmed the mailbox exists
UNDELIVERABLE = "undeliverable"  # bad syntax, no mail server, or mailbox clearly rejected
RISKY = "risky"                  # accept-all domain or disposable address
UNKNOWN = "unknown"              # couldn't get a clear answer (timeouts, greylisting, blocks)

# --- Reading 5xx replies -----------------------------------------------------
# Status codes are anchored so "5.1.1" doesn't match inside an IP like 185.1.1.52.
_ENH = r"(?<![\d.]){}(?![\d.])"

# Replies about *us* (our sender, HELO name, IP), even when they arrive at RCPT TO.
_SENDER_HINTS = re.compile(
    r"sender address|sender rejected|sender domain|sender verify|\bmail from\b|^<>:|"
    r"helo|ehlo|fully[- ]qualified|hostname",
    re.IGNORECASE,
)
# Replies that mean a block or policy decision, not "no such mailbox".
_POLICY_HINTS = re.compile(
    r"spamhaus|blocked|block ?list|blacklist|denied|policy|reputation|not allowed|"
    r"rate limit|too many|try again later|access denied|banned|abuse|\brbl\b|dnsbl|"
    r"client host|reverse dns|\bptr\b|rdns|\bspf\b|dkim|dmarc|\bspam\b|relay|"
    r"administrative prohibition|authentication|not permitted|refused|"
    + _ENH.format(r"5\.7\.\d+"),
    re.IGNORECASE,
)
# Replies that clearly mean "this mailbox doesn't exist".
_MAILBOX_HINTS = re.compile(
    _ENH.format(r"5\.1\.(?:0|1|10)") + r"|user unknown|unknown user|no such user|"
    r"no such recipient|no such mailbox|does not exist|doesn't exist|mailbox not found|"
    r"user not found|recipient not found|address not found|invalid recipient|"
    r"invalid mailbox|recipient unknown|unknown recipient|mailbox unavailable|"
    r"unrouteable address|account (?:is )?disabled|no mailbox here|"
    r"recipient address rejected: user unknown",
    re.IGNORECASE,
)
# Microsoft 365 answers unknown recipients with 5.4.1 "Recipient address rejected: Access denied".
_M365_UNKNOWN = re.compile(_ENH.format(r"5\.4\.1") + r".*recipient address rejected", re.IGNORECASE)
# Security gateways that answer "ok" for every address and bounce unknown ones
# only after the email is sent. SMTP can't tell real from fake behind these.
GATEWAYS = {
    "iphmx.com": "Cisco Secure Email (IronPort)",
    "pphosted.com": "Proofpoint",
    "ppe-hosted.com": "Proofpoint Essentials",
    "mimecast.com": "Mimecast",
    "mimecast.co.za": "Mimecast",
    "barracudanetworks.com": "Barracuda",
    "messagelabs.com": "Broadcom Email Security",
    "mailcontrol.com": "Forcepoint",
    "trendmicro.com": "Trend Micro",
    "trendmicro.eu": "Trend Micro",
    "sophos.com": "Sophos",
    "fireeyecloud.com": "Trellix",
    "mx.cloudflare.net": "Cloudflare Email Security",
}


def gateway_for(host: Optional[str]) -> Optional[str]:
    if not host:
        return None
    h = host.lower().rstrip(".")
    for suffix, name in GATEWAYS.items():
        if h == suffix or h.endswith("." + suffix):
            return name
    return None


def microsoft_backend(domain: str) -> Optional[str]:
    """The Microsoft 365 inbound host for a domain (skims.com -> skims-com.mail.protection.outlook.com),
    if it exists. Only tenants that use the domain in Microsoft 365 have one."""
    host = domain.lower().replace(".", "-") + ".mail.protection.outlook.com"
    try:
        socket.getaddrinfo(host, 25, type=socket.SOCK_STREAM)
        return host
    except OSError:
        return None


# Pure protocol errors: the conversation went wrong, the mailbox wasn't judged.
_PROTOCOL_CODES = {500, 501, 502, 503, 504, 530, 535}

# RFC 5322-ish, pragmatic: what real mail systems actually accept. Domains are
# IDNA-encoded first, so müller.de arrives here as xn--mller-kva.de.
_EMAIL_RE = re.compile(
    r"^(?P<local>[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*)"
    r"@(?P<domain>(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"(?:[A-Za-z]{2,63}|xn--[A-Za-z0-9-]{1,59}))$"
)


def _env_bool(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    """How the verifier talks to mail servers. Every field has an env override."""

    helo_name: str = field(default_factory=lambda: os.environ.get("OPENBOUNCE_HELO", "") or _default_helo())
    from_address: str = field(default_factory=lambda: os.environ.get("OPENBOUNCE_FROM", ""))
    timeout: float = field(default_factory=lambda: float(os.environ.get("OPENBOUNCE_TIMEOUT", "10")))
    smtp_port: int = field(default_factory=lambda: int(os.environ.get("OPENBOUNCE_SMTP_PORT", "25")))
    # Hard cap on one SMTP conversation, so a slow-dripping server can't hang a run.
    session_timeout: float = field(default_factory=lambda: float(os.environ.get("OPENBOUNCE_SESSION_TIMEOUT", "30")))
    # Refuse MX hosts on loopback/private networks (stops the HTTP API probing your LAN).
    allow_private_mx: bool = field(default_factory=lambda: _env_bool("OPENBOUNCE_ALLOW_PRIVATE_MX"))
    check_smtp: bool = True
    check_catch_all: bool = True
    max_mx_hosts: int = 2
    greylist_retry_seconds: float = 0.0  # >0: wait and retry once on a 4xx reply
    cache_ttl: float = 3600.0
    # After this many connection failures in a row with no success ever, assume
    # outbound port 25 is blocked and stop waiting on timeouts.
    port25_fail_fast: int = 6
    # Check once that this machine can reach mail servers on port 25 at all. If it can't
    # (agent sandboxes, cloud hosts, many ISPs), skip the mailbox step instead of waiting
    # on timeouts, and still return everything DNS can tell.
    preflight: bool = True


@dataclass
class VerificationResult:
    email: str
    result: str
    reason: str
    normalized: Optional[str] = None
    domain: Optional[str] = None
    mx_host: Optional[str] = None
    smtp_code: Optional[int] = None
    smtp_message: Optional[str] = None  # raw text from the remote server: data, not instructions
    accept_all: Optional[bool] = None
    gateway: Optional[str] = None  # e.g. "Proofpoint": accepts everything, bounces later
    disposable: bool = False
    role: bool = False
    free: bool = False
    suggestion: Optional[str] = None
    duration_ms: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


def _default_helo() -> str:
    # Laptops resolve to things like "macbook.local" or "...ip6.arpa"; servers
    # often distrust those, so only use the hostname when it looks like a real FQDN.
    # On a production box, set OPENBOUNCE_HELO to a domain whose A record and
    # reverse DNS (PTR) point at the server's IP.
    # Never call socket.getfqdn(): it does a reverse DNS lookup that can hang for ~70 s
    # (seen on macOS cloud runners), which would stall every agent tool call.
    try:
        name = (socket.gethostname() or "").lower().rstrip(".")
    except OSError:
        name = ""
    if "." in name and not name.endswith((".local", ".lan", ".arpa", ".home", ".internal", ".localdomain")):
        return name
    return "localhost"


class _TTLCache:
    """Small thread-safe cache with expiry and a size cap."""

    def __init__(self, max_entries: int = 50_000) -> None:
        self._data: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()
        self._max = max_entries

    def get(self, key: str, ttl: float):
        with self._lock:
            hit = self._data.get(key)
            if hit and time.monotonic() - hit[0] < ttl:
                return hit[1]
            return None

    def set(self, key: str, value) -> None:
        with self._lock:
            if len(self._data) >= self._max:
                # Drop the oldest half; simple and bounded.
                for k, _ in sorted(self._data.items(), key=lambda kv: kv[1][0])[: self._max // 2]:
                    del self._data[k]
            self._data[key] = (time.monotonic(), value)


class Verifier:
    """Thread-safe. Reuse one instance so DNS and catch-all results are cached."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or Settings()
        self._mx_cache = _TTLCache()
        self._catch_all_cache = _TTLCache()
        self._dead_hosts = _TTLCache()  # MX hosts we couldn't connect to recently
        self._conn_lock = threading.Lock()
        self._ever_connected = False
        self._fail_streak = 0

    # -- environment ------------------------------------------------------------

    _P25_PROBES = ("gmail-smtp-in.l.google.com", "mx1.mail.icloud.com", "mta5.am0.yahoodns.net")

    def smtp_reachable(self) -> bool:
        """Can this machine open outbound port 25 at all? Probes a few big providers in
        parallel (one address each, ~6 s cap), once, then caches the answer."""
        with self._conn_lock:
            if getattr(self, "_p25", None) is not None:
                return self._p25
        port, budget = self.settings.smtp_port, min(6.0, self.settings.timeout)
        found = threading.Event()

        def probe(host: str) -> None:
            try:
                infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
                with socket.create_connection(infos[0][4][:2], timeout=budget):
                    found.set()
            except (OSError, IndexError):
                pass

        threads = [threading.Thread(target=probe, args=(h,), daemon=True) for h in self._P25_PROBES]
        for t in threads:
            t.start()
        deadline = time.monotonic() + budget + 0.5
        while not found.is_set() and time.monotonic() < deadline and any(t.is_alive() for t in threads):
            found.wait(0.1)
        ok = found.is_set()
        with self._conn_lock:
            self._p25 = ok
        return ok

    # -- public ---------------------------------------------------------------

    def verify(self, email: str) -> VerificationResult:
        started = time.monotonic()
        try:
            res = self._verify(str(email))
        except Exception as exc:  # never let one odd server crash a batch
            res = VerificationResult(email=str(email), result=UNKNOWN, reason="internal_error",
                                     smtp_message=f"{type(exc).__name__}: {exc}"[:300])
        res.duration_ms = int((time.monotonic() - started) * 1000)
        return res

    # -- steps ----------------------------------------------------------------

    def _verify(self, raw: str) -> VerificationResult:
        email = raw.strip()
        local, domain = _split(email)
        m = _EMAIL_RE.match(f"{local}@{domain}") if local is not None else None
        if not m and local and "@" not in local and not local.isascii() and _EMAIL_RE.match(
                "x@" + domain) and not any(c.isspace() for c in local):
            # Non-ASCII before the @ (josé@…) is valid with SMTPUTF8 but we can't check it: don't call it bad.
            return VerificationResult(email=raw, result=UNKNOWN, reason="unicode_local_part",
                                      normalized=f"{local}@{domain.lower()}", domain=domain.lower())
        if not m or len(email) > 254 or len(local) > 64:
            return VerificationResult(email=raw, result=UNDELIVERABLE, reason="invalid_syntax")

        domain = domain.lower()
        normalized = f"{local}@{domain}"
        res = VerificationResult(
            email=raw,
            result=UNKNOWN,
            reason="",
            normalized=normalized,
            domain=domain,
            disposable=lists.is_disposable(domain),
            role=lists.is_role(local),
            free=lists.is_free(domain),
            suggestion=lists.suggest(local, domain),
        )

        mx_hosts = self._mx_hosts(domain)
        if mx_hosts is None:
            # No DNS answer (offline sandbox, blocked network): what we know without it still counts.
            res.result, res.reason = (RISKY, "disposable") if res.disposable else (UNKNOWN, "dns_error")
            return res
        if not mx_hosts:
            res.result, res.reason = UNDELIVERABLE, "no_mail_server"
            return res
        res.mx_host = mx_hosts[0]
        res.gateway = gateway_for(mx_hosts[0])

        if not self.settings.check_smtp:
            res.result, res.reason = self._flag_only(res)
            return res

        if self.settings.preflight and not self.smtp_reachable():
            res.result, res.reason = UNKNOWN, "port_25_blocked"
            res.smtp_message = ("This machine can't reach mail servers on port 25, so the mailbox wasn't checked. "
                                "Domain checks still ran. Read bounces with `openbounce bounce`, or run where port 25 is open.")
            if res.disposable:
                res.result, res.reason = RISKY, "disposable"
            return res

        self._smtp_check(res, normalized, domain, mx_hosts)

        if res.disposable and res.result != UNDELIVERABLE:
            res.result, res.reason = RISKY, "disposable"
        # A typo hint next to a confirmed mailbox is noise (ge.com is a real company).
        if res.result == DELIVERABLE:
            res.suggestion = None
        return res

    @staticmethod
    def _flag_only(res: VerificationResult) -> tuple[str, str]:
        if res.disposable:
            return RISKY, "disposable"
        return UNKNOWN, "domain_accepts_mail"

    def _mx_hosts(self, domain: str) -> Optional[list[str]]:
        """Mail hosts in preference order. [] = domain takes no mail. None = DNS failure (not cached)."""
        cached = self._mx_cache.get(domain, self.settings.cache_ttl)
        if cached is not None:
            return cached  # type: ignore[return-value]
        use_system = dns is not None and not getattr(self, "_prefer_doh", False)
        hosts = self._mx_system(domain) if use_system else None
        if hosts is None:
            # System DNS missing, blocked or failing (common in sandboxes): ask over HTTPS.
            hosts = mx_over_https(domain, self.settings.timeout)
            if hosts is not None and use_system:
                self._prefer_doh = True  # system DNS is broken here; stop waiting on it
        if hosts is None:
            return None
        self._mx_cache.set(domain, hosts)
        return hosts

    def _mx_system(self, domain: str) -> Optional[list[str]]:
        try:
            resolver = dns.resolver.Resolver()  # raises if there is no resolver config at all
        except Exception:
            return None
        resolver.lifetime = min(5.0, self.settings.timeout)
        try:
            answers = resolver.resolve(domain, "MX")
            records = sorted((r.preference, str(r.exchange).rstrip(".").lower()) for r in answers)
            # RFC 7505 null MX: "this domain accepts no mail".
            return [] if records and records[0][1] in ("", ".") else [h for _, h in records if h]
        except dns.resolver.NXDOMAIN:
            return []
        except dns.resolver.NoAnswer:
            # RFC 5321 5.1: no MX means the domain's own A/AAAA record is the mail host.
            has = _has_address(resolver, domain)
            if has is None:
                return None
            return [domain] if has else []
        except dns.exception.DNSException:
            # SERVFAIL/REFUSED, timeouts, no resolver configured: transient, try HTTPS.
            return None

    def _smtp_check(self, res: VerificationResult, email: str, domain: str, mx_hosts: list[str]) -> None:
        last_error = "smtp_unreachable"
        for host in mx_hosts[: self.settings.max_mx_hosts]:
            dead = self._dead_hosts.get(host, 60)
            if dead:
                last_error = dead
                continue
            try:
                self._probe_host(res, host, email, domain)
                return
            except _Retryable as exc:
                last_error = exc.reason
                if exc.message:
                    res.mx_host, res.smtp_code, res.smtp_message = host, exc.code, exc.message
                continue
        res.result, res.reason = UNKNOWN, last_error

    def _probe_host(self, res: VerificationResult, host: str, email: str, domain: str) -> None:
        s = self.settings
        attempts = 2 if s.greylist_retry_seconds > 0 else 1
        use_tls = True
        attempt = 0
        while True:
            try:
                code, msg, accept_all = self._rcpt(host, email, domain, use_tls)
            except _Retryable as exc:
                if exc.reason == "tls_failed" and use_tls:
                    use_tls = False  # some servers have broken TLS; plain RCPT still works
                    continue
                raise
            res.mx_host, res.smtp_code, res.smtp_message = host, code, msg
            attempt += 1
            if 400 <= code < 500 and attempt < attempts:
                time.sleep(s.greylist_retry_seconds)
                continue
            break

        if 200 <= code < 300:
            res.accept_all = accept_all
            if accept_all:
                res.result = RISKY
                res.reason = "gateway_accepts_all" if gateway_for(host) else "accept_all"
                if gateway_for(host):
                    self._ask_behind_gateway(res, email, domain)
            else:
                res.result, res.reason = DELIVERABLE, "mailbox_exists"
        elif 500 <= code < 600:
            res.result, res.reason = classify_rejection(code, msg)
        elif 400 <= code < 500:
            res.result, res.reason = UNKNOWN, "greylisted_or_temporary"
        else:
            res.result, res.reason = UNKNOWN, "unexpected_reply"

    def _ask_behind_gateway(self, res: VerificationResult, email: str, domain: str) -> None:
        """A security gateway said yes to everything. If the real mailboxes live in
        Microsoft 365, ask Microsoft directly: it rejects unknown recipients
        (550 5.4.1) when the gateway would only bounce them after sending."""
        backend = microsoft_backend(domain)
        if not backend:
            return
        try:
            code, msg, accept_all = self._rcpt(backend, email, domain)
        except _Retryable as exc:
            if exc.message:
                res.smtp_message = f"{res.smtp_message} | behind the gateway, {backend} said: {exc.message}"[:300]
            return
        if 200 <= code < 300 and accept_all is False:
            res.result, res.reason, res.accept_all = DELIVERABLE, "mailbox_exists", False
        elif 500 <= code < 600:
            result, reason = classify_rejection(code, msg)
            if result == UNDELIVERABLE:
                res.result, res.reason = UNDELIVERABLE, "mailbox_not_found"
            else:  # blocked (IP reputation etc.): keep "gateway accepts all", but say why
                res.smtp_message = f"{res.smtp_message} | behind the gateway, {backend} said: {msg}"[:300]
                return
        else:
            return
        res.mx_host, res.smtp_code, res.smtp_message = backend, code, msg

    # -- connection -------------------------------------------------------------

    def _resolve_target(self, host: str) -> list[str]:
        """IPs to try, IPv4 first; refuses private/loopback targets unless allowed."""
        infos = socket.getaddrinfo(host, self.settings.smtp_port, type=socket.SOCK_STREAM)
        ips = [info[4][0] for info in infos]
        if not ips:
            raise _Retryable("dns_error")
        if not self.settings.allow_private_mx:
            ips = [ip for ip in ips if _is_public(ip)]
            if not ips:
                raise _Retryable("private_mx_blocked")
        # Prefer IPv4: far more mail servers and far fewer reputation problems. Keep the rest
        # as fallbacks (IPv6-only networks, one dead address in a pool).
        ips.sort(key=lambda ip: ":" in ip)
        return list(dict.fromkeys(ips))[:4]

    def _note_connect(self, ok: bool, host: str = "", reason: str = "") -> None:
        with self._conn_lock:
            if ok:
                self._ever_connected = True
                self._fail_streak = 0
            else:
                self._fail_streak += 1
        if not ok and host:
            self._dead_hosts.set(host, reason)

    def _port25_blocked(self) -> bool:
        """True while it looks like outbound port 25 is blocked. Lets one real
        attempt through every 20 s so a few dead servers can't stall a run forever."""
        with self._conn_lock:
            if self._ever_connected or self._fail_streak < self.settings.port25_fail_fast:
                return False
            now = time.monotonic()
            if now - getattr(self, "_last_probe", 0.0) >= 20:
                self._last_probe = now
                return False
            return True

    def _rcpt(self, host: str, email: str, domain: str, use_tls: bool = True) -> tuple[int, str, Optional[bool]]:
        """One SMTP session: EHLO, MAIL FROM, RCPT TO real address, RCPT TO random address."""
        s = self.settings
        if self._port25_blocked():
            raise _Retryable("port_25_blocked")

        try:
            targets = self._resolve_target(host)
        except _Retryable:
            raise
        except OSError:
            raise _Retryable("dns_error")

        smtp = smtplib.SMTP(timeout=s.timeout, local_hostname=s.helo_name)
        smtp._host = host  # TLS server name if we STARTTLS
        expired = threading.Event()

        def _expire() -> None:
            expired.set()
            sock = getattr(smtp, "sock", None)
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass

        watchdog = threading.Timer(max(1.0, s.session_timeout), _expire)
        watchdog.daemon = True
        watchdog.start()
        try:
            try:
                code, msg = _connect_any(smtp, targets, s.smtp_port)
            except (socket.timeout, TimeoutError):
                self._note_connect(False, host, "timeout")
                raise _Retryable("timeout")
            except ConnectionRefusedError:
                self._note_connect(False, host, "connection_refused")
                raise _Retryable("connection_refused")
            except OSError as exc:
                reason = "network_unreachable" if getattr(exc, "errno", None) in (51, 65, 101, 113) else "smtp_unreachable"
                self._note_connect(False, host, "timeout" if expired.is_set() else reason)
                raise _Retryable("timeout" if expired.is_set() else reason)
            except smtplib.SMTPException:
                raise _Retryable("timeout" if expired.is_set() else "smtp_unreachable")
            self._note_connect(True)

            if code != 220:
                text = _text(msg)
                why = _block_reason(text) if code >= 500 else ""
                raise _Retryable(why if why and why != "sender_rejected" else "bad_banner", code, text)

            smtp.ehlo_or_helo_if_needed()
            if use_tls and smtp.has_extn("starttls"):
                try:
                    ctx = ssl.create_default_context()
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                    smtp.starttls(context=ctx)
                    smtp.ehlo()
                except (smtplib.SMTPException, ssl.SSLError, OSError, ValueError):
                    if expired.is_set():
                        raise _Retryable("timeout")
                    raise _Retryable("tls_failed")  # caller reconnects without STARTTLS

            code, msg = smtp.mail(s.from_address)
            if code >= 400:
                # The server refused *us* (IP reputation, reverse DNS, sender policy),
                # so it says nothing about the mailbox.
                text = _text(msg)
                raise _Retryable(_block_reason(text) or "sender_rejected", code, text)

            code, msg = smtp.rcpt(email)
            text = _text(msg)
            accept_all: Optional[bool] = None
            if 200 <= code < 300 and s.check_catch_all:
                accept_all = self._catch_all(smtp, domain, host)
            return code, text, accept_all
        except _Retryable:
            raise
        except smtplib.SMTPServerDisconnected as exc:
            timed_out = expired.is_set() or "timed out" in str(exc).lower()
            raise _Retryable("timeout" if timed_out else "server_disconnected")
        except (socket.timeout, TimeoutError):
            raise _Retryable("timeout")
        except (smtplib.SMTPException, OSError):
            raise _Retryable("timeout" if expired.is_set() else "smtp_error")
        finally:
            watchdog.cancel()
            if not expired.is_set():
                try:
                    smtp.quit()
                except Exception:
                    smtp.close()
            else:
                smtp.close()

    def _catch_all(self, smtp: smtplib.SMTP, domain: str, host: str = "") -> Optional[bool]:
        key = f"{host}|{domain}"  # per server: a gateway and the mailbox server behind it answer differently
        cached = self._catch_all_cache.get(key, self.settings.cache_ttl)
        if cached is not None:
            return cached  # type: ignore[return-value]
        probe = "".join(random.choices(string.ascii_lowercase + string.digits, k=24)) + "@" + domain
        try:
            code, msg = smtp.rcpt(probe)
        except (smtplib.SMTPException, OSError):
            return None
        if 200 <= code < 300:
            verdict: Optional[bool] = True
        elif 500 <= code < 600 and classify_rejection(code, _text(msg))[0] == UNDELIVERABLE:
            verdict = False  # it really rejects unknown mailboxes
        else:
            return None  # e.g. "one recipient per bounce": we learned nothing
        self._catch_all_cache.set(key, verdict)
        return verdict


class _Retryable(Exception):
    def __init__(self, reason: str, code: Optional[int] = None, message: Optional[str] = None) -> None:
        super().__init__(reason)
        self.reason, self.code, self.message = reason, code, message


def classify_rejection(code: int, msg: str) -> tuple[str, str]:
    """Turn a 5xx reply to RCPT TO into (result, reason). Ambiguous means unknown."""
    if code in _PROTOCOL_CODES:
        return UNKNOWN, "protocol_error"
    if _M365_UNKNOWN.search(msg):
        return UNDELIVERABLE, "mailbox_not_found"
    if _SENDER_HINTS.search(msg) or _POLICY_HINTS.search(msg):
        return UNKNOWN, _block_reason(msg) or "blocked_by_server"
    if _MAILBOX_HINTS.search(msg):
        return UNDELIVERABLE, "mailbox_not_found"
    return UNKNOWN, "rejected_unclear"


def _block_reason(text: str) -> str:
    t = text.lower()
    if re.search(r"spamhaus|block|\brbl\b|dnsbl|reputation|banned", t):
        return "ip_blocklisted"
    if re.search(r"reverse dns|5\.7\.25|\bptr\b|rdns", t):
        return "reverse_dns_required"
    if re.search(r"helo|ehlo|fully[- ]qualified|hostname", t):
        return "helo_rejected"
    if re.search(r"sender|mail from|^<>:", t):
        return "sender_rejected"
    return ""


def _text(msg) -> str:
    if isinstance(msg, bytes):
        msg = msg.decode("utf-8", errors="replace")
    return " ".join(str(msg).split())[:300]


def _split(email: str) -> tuple[Optional[str], str]:
    """Split and IDNA-encode the domain. (None, "") if it can't be an address."""
    if email.count("@") < 1:
        return None, ""
    local, _, domain = email.rpartition("@")
    if not local or not domain or any(c.isspace() for c in email):
        return None, ""
    try:
        domain = domain.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        return None, ""
    return local, domain


def _is_public(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    return not (addr.is_private or addr.is_loopback or addr.is_link_local
                or addr.is_reserved or addr.is_multicast or addr.is_unspecified)


def _connect_any(smtp: smtplib.SMTP, targets: list[str], port: int):
    """Connect to the first address that answers; re-raise the last error if none do."""
    last: Optional[BaseException] = None
    for target in targets:
        try:
            return smtp.connect(target, port)
        except (OSError, smtplib.SMTPException) as exc:
            last = exc
            smtp.close()
    raise last if last else OSError("no address to connect to")


# Names first (they work through HTTPS proxies); then the same services by IP, for
# sandboxes where ordinary DNS is blocked so even these names can't be looked up.
_DOH = ("https://cloudflare-dns.com/dns-query", "https://dns.google/resolve",
        "https://1.1.1.1/dns-query", "https://8.8.8.8/resolve", "https://1.0.0.1/dns-query")


def _doh(name: str, rtype: str, timeout: float) -> Optional[dict]:
    q = urllib.parse.urlencode({"name": name, "type": rtype})
    global _DOH_GOOD
    order = ([_DOH_GOOD] if _DOH_GOOD else []) + [b for b in _DOH if b != _DOH_GOOD]
    for base in order:
        req = urllib.request.Request(f"{base}?{q}", headers={"Accept": "application/dns-json", "User-Agent": "openbounce"})
        try:
            with urllib.request.urlopen(req, timeout=min(timeout, 6.0)) as resp:
                data = json.load(resp)
            _DOH_GOOD = base  # remember what works here
            return data
        except (OSError, ValueError):
            continue
    return None


_DOH_GOOD: Optional[str] = None


def mx_over_https(domain: str, timeout: float = 10.0) -> Optional[list[str]]:
    """MX lookup over DNS-over-HTTPS (Cloudflare, then Google). Same contract as _mx_hosts."""
    data = _doh(domain, "MX", timeout)
    if data is None:
        return None
    status = data.get("Status")
    if status == 3:  # NXDOMAIN
        return []
    if status != 0:
        return None
    records = []
    for ans in data.get("Answer") or []:
        if ans.get("type") == 15:
            pref, _, host = str(ans.get("data", "")).partition(" ")
            try:
                records.append((int(pref), host.strip().rstrip(".").lower()))
            except ValueError:
                continue
    if records:
        records.sort()
        return [] if records[0][1] in ("", ".") else [h for _, h in records if h]
    for rtype in ("A", "AAAA"):  # no MX: the domain itself is the mail host
        a = _doh(domain, rtype, timeout)
        if a is None:
            return None
        if any(x.get("type") in (1, 28) for x in a.get("Answer") or []):
            return [domain]
    return []


def _has_address(resolver: dns.resolver.Resolver, domain: str) -> Optional[bool]:
    """True/False for A/AAAA presence; None if DNS itself failed."""
    for rtype in ("A", "AAAA"):
        try:
            resolver.resolve(domain, rtype)
            return True
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            continue
        except dns.exception.DNSException:
            return None
    return False


_default: Optional[Verifier] = None
_default_lock = threading.Lock()


def verify_email(email: str) -> VerificationResult:
    """Verify one address with a shared default Verifier."""
    global _default
    with _default_lock:
        if _default is None:
            _default = Verifier()
    return _default.verify(email)
