"""Command line: openbounce check | csv | doctor | mcp | serve | update-lists"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import socket
import sys
import urllib.request
from collections import Counter

from . import __version__
from .batch import DEFAULT_DOMAIN_DELAY, DEFAULT_PER_DOMAIN, DEFAULT_WORKERS, verify_many
from .verifier import Settings, VerificationResult, Verifier

RESULT_FIELDS = list(VerificationResult.__dataclass_fields__)
DISPOSABLE_LIST_URL = (
    "https://raw.githubusercontent.com/disposable-email-domains/"
    "disposable-email-domains/main/disposable_email_blocklist.conf"
)


def _settings(args) -> Settings:
    s = Settings()
    if args.helo:
        s.helo_name = args.helo
    if args.sender is not None:
        s.from_address = args.sender
    if args.timeout:
        s.timeout = args.timeout
    if args.no_smtp:
        s.check_smtp = False
    if getattr(args, "retry_greylist", 0):
        s.greylist_retry_seconds = args.retry_greylist
    return s


def _verifier(args):
    """Local SMTP checks, or a hosted server (--api / OPENBOUNCE_API_URL) when port 25 is blocked here."""
    from .client import RemoteVerifier, remote_from_env
    if getattr(args, "api", None):
        return RemoteVerifier(args.api, os.environ.get("OPENBOUNCE_API_KEY") or None)
    return remote_from_env() or Verifier(_settings(args))


def cmd_check(args) -> int:
    verifier = _verifier(args)
    results = [verifier.verify(e) for e in args.emails]
    if args.json or len(results) > 1 and not sys.stdout.isatty():
        print(json.dumps([r.to_dict() for r in results] if len(results) > 1 else results[0].to_dict(), indent=2))
    else:
        for r in results:
            extra = []
            if r.suggestion:
                extra.append(f"did you mean {r.suggestion}?")
            if r.role:
                extra.append("role address")
            if r.free:
                extra.append("free provider")
            tail = f"  ({', '.join(extra)})" if extra else ""
            print(f"{r.email}: {r.result} [{r.reason}]{tail}")
    _warn_if_port25_blocked(results)
    return 0 if all(r.result == "deliverable" for r in results) else 1


_CONNECT_FAIL = {"timeout", "connection_refused", "network_unreachable", "smtp_unreachable", "port_25_blocked"}


def _warn_if_port25_blocked(results) -> None:
    """Every SMTP attempt failed to connect: almost always outbound port 25 is blocked here."""
    tried = [r for r in results if r.mx_host and r.result == "unknown"]
    if tried and len(tried) == len([r for r in results if r.mx_host]) and all(r.reason in _CONNECT_FAIL for r in tried):
        print(
            "\nnote: openbounce couldn't reach any mail server, so these are 'unknown', not bad addresses.\n"
            "      Outbound port 25 looks blocked on this network (common on cloud hosts and some ISPs).\n"
            "      Run `openbounce doctor` to confirm. Then either point at a hosted server\n"
            "      (OPENBOUNCE_API_URL=https://... openbounce check ...) or run it on a machine that allows port 25:\n"
            "      https://github.com/levychain/openbounce/blob/main/docs/hosted.md",
            file=sys.stderr,
        )


def _read_csv(path: str) -> tuple[list[str], list[dict]]:
    """Read a CSV the way Excel and CRMs actually export them (UTF-8, UTF-16, Windows-1252)."""
    raw = open(path, "rb").read()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    rows = list(reader)
    return list(reader.fieldnames or []), rows


def _safe_cell(value):
    # Stop spreadsheet apps from running server-supplied text as a formula.
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def cmd_csv(args) -> int:
    if os.path.abspath(args.input) == os.path.abspath(args.output):
        print("Input and output are the same file; pick a different -o so your original isn't overwritten.", file=sys.stderr)
        return 2
    fields, rows = _read_csv(args.input)
    if args.column not in fields:
        print(f"Column '{args.column}' not found. Columns: {fields}  (use -c to pick one)", file=sys.stderr)
        return 2
    emails = [row[args.column] for row in rows if (row.get(args.column) or "").strip()]

    done: set[str] = set()
    keep: list[dict] = []
    if os.path.exists(args.output) and not args.fresh:
        out_fields, existing = _read_csv(args.output)
        if "email" not in out_fields or "result" not in out_fields:
            print(f"{args.output} exists but isn't an openbounce results file. Use --fresh to overwrite it or pick another -o.", file=sys.stderr)
            return 2
        keep = [r for r in existing if not (args.retry_unknown and r.get("result") == "unknown")]
        done = {r["email"].strip().lower() for r in keep}
        if done:
            retried = len(existing) - len(keep)
            note = f", re-checking {retried:,} unknown" if args.retry_unknown else ""
            print(f"Resuming: {len(done):,} already in {args.output}{note}", file=sys.stderr)
    todo = [e for e in emails if e.strip().lower() not in done]
    if args.limit:
        todo = todo[: args.limit]
    print(f"Verifying {len(set(e.strip().lower() for e in todo)):,} addresses...", file=sys.stderr)

    rewrite = args.fresh or not done or args.retry_unknown
    out = open(args.output, "w" if rewrite else "a", newline="", encoding="utf-8")
    writer = csv.DictWriter(out, fieldnames=RESULT_FIELDS, extrasaction="ignore")
    if rewrite:
        writer.writeheader()
        for r in keep:
            writer.writerow(r)
    counts: Counter[str] = Counter()
    warned = False

    def on_result(r: VerificationResult) -> None:
        nonlocal warned
        writer.writerow({k: _safe_cell(v) for k, v in r.to_dict().items()})
        out.flush()
        counts[r.result] += 1
        n = sum(counts.values())
        if n == 50 and counts["unknown"] > 35 and not warned:
            warned = True
            print("  ! Most results so far are 'unknown'. This machine may not be able to reach mail\n"
                  "    servers on port 25. Run `openbounce doctor` (Ctrl-C to stop; rerun to resume).", file=sys.stderr)
        if n % 100 == 0:
            print(f"  {n:,} done  {dict(counts)}", file=sys.stderr)

    try:
        verify_many(todo, _verifier(args), workers=args.workers, domain_delay=args.delay,
                    on_result=on_result, per_domain=args.per_domain)
    except KeyboardInterrupt:
        print(f"\nStopped. {sum(counts.values()):,} saved to {args.output}; run the same command to resume.", file=sys.stderr)
        return 130
    finally:
        out.close()
    print(f"Done. {dict(counts)} -> {args.output}", file=sys.stderr)
    return 0


def cmd_bounce(args) -> int:
    """Turn bounce emails into results. Works offline; no port 25 needed."""
    from .bounce import read_bounces
    if not args.files or args.files == ["-"]:
        messages = [sys.stdin.buffer.read()]
    else:
        messages = []
        for path in args.files:
            if os.path.isdir(path):
                for name in sorted(os.listdir(path)):
                    if name.lower().endswith((".eml", ".txt", ".msg")):
                        messages.append(open(os.path.join(path, name), "rb").read())
            else:
                messages.append(open(path, "rb").read())
    results = read_bounces(messages)
    if not results:
        print("No failed recipients found. Paste the whole bounce, or pass the .eml file.", file=sys.stderr)
        return 1
    if args.json or not sys.stdout.isatty():
        print(json.dumps([r.to_dict() for r in results], indent=2))
    else:
        for r in results:
            print(f"{r.email}: {r.result} [{r.reason}]  {(r.smtp_message or '')[8:110]}")
    return 0


def cmd_doctor(args) -> int:
    """Check this machine can do SMTP verification (port 25 egress is the usual blocker)."""
    ok = True
    print(f"openbounce {__version__}")
    s = Settings()
    print(f"HELO name: {s.helo_name}   MAIL FROM: <{s.from_address}>")
    for host in ("gmail-smtp-in.l.google.com", "mta5.am0.yahoodns.net"):
        try:
            with socket.create_connection((host, 25), timeout=8) as sock:
                sock.settimeout(8)
                banner = sock.recv(256).decode(errors="replace").strip()
            print(f"  port 25 -> {host}: OK ({banner[:60]})")
        except OSError as exc:
            ok = False
            print(f"  port 25 -> {host}: BLOCKED ({exc})")
    if not ok:
        print(
            "\nOutbound port 25 looks blocked. Most home ISPs and AWS/GCP/Azure block it.\n"
            "openbounce still checks syntax, DNS (over HTTPS if needed), typos, throwaway domains\n"
            "and security gateways here. For mailbox answers, read the bounces you get:\n"
            "  openbounce bounce <bounce.eml or folder>     (or paste a bounce into: openbounce bounce)\n"
            "or run openbounce on a machine where port 25 is open."
        )
    return 0 if ok else 1


def cmd_serve(args) -> int:
    public = args.public or int(os.environ.get("OPENBOUNCE_PUBLIC_LIMIT", "0") or 0)
    try:
        from .server import serve as serve_full
    except ImportError:  # no mcp extra: JSON API only
        from .http_api import serve as serve_json
        serve_json(args.host, args.port, args.insecure or public > 0)
        return 0
    serve_full(args.host, args.port, insecure=args.insecure, public_limit=public, trust_proxy=args.trust_proxy)
    return 0


def cmd_update_lists(args) -> int:
    from .lists import USER_LIST

    target = args.output or str(USER_LIST)
    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    print(f"Downloading {DISPOSABLE_LIST_URL}")
    with urllib.request.urlopen(DISPOSABLE_LIST_URL, timeout=30) as resp:
        text = resp.read().decode("utf-8")
    domains = sorted({line.strip().lower() for line in text.splitlines() if line.strip() and not line.startswith("#")})
    with open(target, "w", encoding="utf-8") as fh:
        fh.write("# From github.com/disposable-email-domains/disposable-email-domains (CC0)\n")
        fh.write("\n".join(domains) + "\n")
    print(f"Wrote {len(domains):,} domains to {target} (loaded on top of the bundled list)")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="openbounce", description="Free email verification for people and AI agents.")
    p.add_argument("--version", action="version", version=f"openbounce {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def smtp_opts(sp):
        sp.add_argument("--helo", help="HELO/EHLO name (default: this host's FQDN; env OPENBOUNCE_HELO)")
        sp.add_argument("--sender", help="MAIL FROM address (default: null sender <>; env OPENBOUNCE_FROM)")
        sp.add_argument("--timeout", type=float, help="seconds per network step (default 10)")
        sp.add_argument("--no-smtp", action="store_true", help="skip the mail-server check (syntax, DNS and lists only)")
        sp.add_argument("--retry-greylist", type=float, default=0, metavar="SECONDS",
                        help="on a temporary 4xx reply, wait this long and retry once")
        sp.add_argument("--api", metavar="URL",
                        help="use a hosted openbounce server instead of checking from here (env OPENBOUNCE_API_URL; key in OPENBOUNCE_API_KEY)")

    c = sub.add_parser("check", help="verify one or more addresses")
    c.add_argument("emails", nargs="+")
    c.add_argument("--json", action="store_true", help="print full JSON results")
    smtp_opts(c)
    c.set_defaults(func=cmd_check)

    b = sub.add_parser("csv", help="verify a CSV of addresses (resumable)")
    b.add_argument("input")
    b.add_argument("-o", "--output", default="verified.csv")
    b.add_argument("-c", "--column", default="email")
    b.add_argument("-w", "--workers", type=int, default=DEFAULT_WORKERS, help="domains checked in parallel")
    b.add_argument("-d", "--delay", type=float, default=DEFAULT_DOMAIN_DELAY, help="seconds between checks on one domain")
    b.add_argument("-p", "--per-domain", type=int, default=DEFAULT_PER_DOMAIN,
                   help="parallel connections to one big domain (default 2; keep it low)")
    b.add_argument("-l", "--limit", type=int)
    b.add_argument("--fresh", action="store_true", help="ignore an existing output file instead of resuming")
    b.add_argument("--retry-unknown", action="store_true",
                   help="when resuming, check addresses that came back unknown again (e.g. an hour later)")
    smtp_opts(b)
    b.set_defaults(func=cmd_csv)

    bo = sub.add_parser("bounce", help="read bounce emails (.eml files, a folder, or pasted text on stdin) into results")
    bo.add_argument("files", nargs="*", help=".eml/.txt files or folders; omit or '-' to read stdin")
    bo.add_argument("--json", action="store_true")
    bo.set_defaults(func=cmd_bounce)

    st = sub.add_parser("selftest", help="end-to-end check of everything an agent uses, in this environment")
    st.set_defaults(func=lambda a: __import__("openbounce.selftest", fromlist=["main"]).main())

    d = sub.add_parser("doctor", help="check this machine can reach mail servers on port 25")
    d.set_defaults(func=cmd_doctor)

    m = sub.add_parser("mcp", help="run the MCP server over stdio (for AI agents)")
    m.set_defaults(func=lambda a: __import__("openbounce.mcp_server", fromlist=["main"]).main() or 0)

    s = sub.add_parser("serve", help="run the JSON HTTP API")
    s.add_argument("--host", default=os.environ.get("OPENBOUNCE_HOST", "127.0.0.1"))
    s.add_argument("--port", type=int, default=int(os.environ.get("OPENBOUNCE_PORT", "8025")))
    s.add_argument("--insecure", action="store_true", help="allow a non-localhost bind without a key or limit")
    s.add_argument("--public", type=int, default=0, metavar="N",
                   help="serve without a key, but at most N checks per caller IP per day (env OPENBOUNCE_PUBLIC_LIMIT)")
    s.add_argument("--trust-proxy", action="store_true",
                   help="read the caller IP from CF-Connecting-IP / X-Forwarded-For (only behind Cloudflare or your own proxy)")
    s.set_defaults(func=cmd_serve)

    u = sub.add_parser("update-lists", help="download the full community disposable-domain list")
    u.add_argument("-o", "--output", help="write here instead of ~/.config/openbounce/disposable_domains.txt")
    u.set_defaults(func=cmd_update_lists)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
