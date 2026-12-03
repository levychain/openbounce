# Edge cases: where email checks break, and what openbounce does

Tested end to end with `tests/sandbox_check.py` (live checks, bounce reader, CSV, and MCP over stdio the way agents connect) in eight locked-down containers: port 25 blocked, port 25 and DNS blocked, no DNS library, Alpine with Python 3.10, HTTPS proxy only, fully offline, read-only non-root, plain Linux. It also runs on every push on real Linux, Windows and macOS cloud machines (`.github/workflows/sandbox.yml`).

openbounce runs on the machine of whoever uses it: your laptop, your server, your agent's sandbox. Nothing is hosted for you, and nothing costs money. These are the environments and mail setups that break naive checkers, and how openbounce handles each one. The rule throughout: **never call a real address dead, and never sit on a timeout.**

## The machine it runs on

| Edge case | Where you hit it | What openbounce does |
|---|---|---|
| **Outbound port 25 blocked** | Grok, ChatGPT and other agent sandboxes; AWS, GCP, Azure; many home ISPs | Checks port 25 once (parallel, ~6 s max). If it's blocked, skips the mailbox step for the whole run (`port_25_blocked`) and still returns everything DNS can tell: dead domains, typos, throwaway domains, security gateways. For mailbox answers, read the bounces you already get (below). |
| **System DNS blocked or broken** | Sandboxes that only allow HTTPS out, no `/etc/resolv.conf`, SERVFAIL resolvers | Falls back to DNS over HTTPS (Cloudflare, then Google). A real "domain doesn't exist" still counts; a failure is `dns_error`, never "dead". |
| **The `dnspython` library won't install** | Locked-down Python environments | Optional: openbounce runs DNS over HTTPS without it. |
| **DNS fully blocked** (even the DNS-over-HTTPS hostnames can't be looked up) | Strict sandboxes | Reaches Cloudflare and Google DNS by IP (`1.1.1.1`, `8.8.8.8`) and remembers what works. |
| **HTTPS only through a proxy** (`HTTPS_PROXY`) | Some cloud agent sandboxes | DNS over HTTPS goes through the proxy; port 25 is reported blocked. |
| **No network at all** | Offline code interpreters | Syntax, throwaway domains, typo suggestions and the bounce reader still work; everything else is `unknown / dns_error`, never "dead". |
| **Slow reverse DNS on the machine itself** | macOS cloud runners | openbounce never calls `getfqdn()`, which hung ~70 s per process there. |
| **Read-only disk, non-root user** | Hardened containers | Runs fine; nothing is written except the CSV output you ask for. |
| **IP on a blocklist** (Spamhaus etc.) | Home and residential connections | Microsoft, Yahoo and others refuse to answer: `ip_blocklisted`, with the server's message. Never treated as a dead address. |
| **No reverse DNS / bad HELO name** | Laptops, fresh servers | `reverse_dns_required` / `helo_rejected`, with the fix in `ask-openbounce`. |
| **IPv6-only network, or one dead address in a mail server's pool** | Some cloud and mobile networks | Tries up to 4 addresses per mail server (IPv4 first). |
| **Agent tool-call time limits** | MCP clients, chat agents | 30 s cap per conversation with a mail server; MCP batches capped at 100; the port-25 preflight means a blocked sandbox answers in seconds, not minutes. |
| **Ctrl-C / killed runs** | Long CSVs | Stops in under a second, keeps results; rerun to resume. |
| **Excel / CRM exports** | UTF-16, Windows-1252 CSVs | Read correctly; the output never overwrites the input. |

## The mail server on the other end

| Edge case | What openbounce does |
|---|---|
| **Accept-all (catch-all) domains** | Tests a random address on the same server. If it's accepted too: `risky / accept_all`, not a false "deliverable". |
| **Security gateways** (Cisco IronPort, Proofpoint, Mimecast, Barracuda…) that say yes to everything and bounce later | Named in `gateway`, result `risky / gateway_accepts_all`. If the mailboxes behind it are in Microsoft 365, openbounce asks Microsoft directly, which gives a real yes or no from a clean IP. |
| **Greylisting** ("try again later") | `unknown / greylisted_or_temporary`; `--retry-greylist 60` or `--retry-unknown` later. |
| **Policy and spam rejections** that mention the recipient | Read as blocks (`unknown`), not as dead mailboxes. Status codes are matched exactly, so an IP like 185.1.1.52 isn't misread as "5.1.1 no such user". |
| **Unclear rejections** | `rejected_unclear` (unknown). openbounce only says undeliverable when the server clearly said "no such mailbox". |
| **Slow-drip tarpits** | Hard deadline per conversation (`OPENBOUNCE_SESSION_TIMEOUT`, 30 s). |
| **Broken STARTTLS** | Reconnects without TLS. |
| **Null sender refused** | `sender_rejected`; set `OPENBOUNCE_FROM`. |
| **Null MX / no MX** | No MX record: uses the domain's own address (RFC 5321). Null MX (RFC 7505): undeliverable. |
| **Non-English letters before the @** (`josé@…`) | `unknown / unicode_local_part`, not "invalid". |
| **Mail servers on private IPs** | Skipped (`private_mx_blocked`) unless `OPENBOUNCE_ALLOW_PRIVATE_MX=1`, so a shared API can't be used to probe a private network. |

## When you can't ask the mail server: read the bounces

Blocked port 25, a blocklisted IP and security gateways all lead to the same place: the real answer arrives later as a bounce email. openbounce reads those, offline:

```bash
openbounce bounce ~/Downloads/bounces/          # a folder of .eml files
openbounce bounce "Undeliverable message.eml"
pbpaste | openbounce bounce                     # pasted bounce text, even from a screenshot
```

Agents use the `read_bounce` MCP tool: paste the bounce text in, get back each failed address with a verdict. It understands standard delivery reports (RFC 3464), Gmail, Outlook and Microsoft 365, Postfix and Exim wording, and it separates a dead mailbox (`bounced_mailbox_not_found`) from a spam-filter or policy block (`bounced_blocked_by_server`, unknown) and from a delay (`bounce_delayed`, unknown).

An agent with access to the user's inbox (a Gmail or Outlook connector) can search for "Undeliverable" or "Mail Delivery" messages and feed them in, so the list cleans itself from real sends.
