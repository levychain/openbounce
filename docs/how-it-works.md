# How openbounce works

Each address goes through these checks, and stops at the first definite answer:

| Step | What it checks | Catches |
|---|---|---|
| 1. Syntax | Is it shaped like a real address? | `jane@@acme`, `a b@c.com` |
| 2. DNS | Does the domain have a mail server (MX, A fallback, RFC 7505 null MX)? | dead and made-up domains |
| 3. Mailbox | Connects to that mail server and asks `RCPT TO:<address>` | `typo.name@gmail.com` that doesn't exist |
| 4. Catch-all | Asks the same server about a random address on the domain | domains that say "yes" to everything |
| Flags | Disposable domain (10,000+ list), role address, free provider, likely typo | `@mailinator.com`, `info@`, `@gmail.con` |

### Results

| `result` | Meaning | What to do |
|---|---|---|
| `deliverable` | The mail server confirmed the mailbox exists | Send |
| `undeliverable` | Bad syntax, the domain takes no mail, or the mailbox doesn't exist | Remove |
| `risky` | The domain accepts every address (`accept_all`), or it's disposable | Send with care, or drop it |
| `unknown` | No clear answer: timeout, greylisting, or the server refused to talk to you | Retry later, or treat as risky |

### Reasons

| `reason` | `result` | Meaning |
|---|---|---|
| `mailbox_exists` | deliverable | The server accepted the address and rejected a random one |
| `invalid_syntax` | undeliverable | Not a valid address |
| `no_mail_server` | undeliverable | The domain doesn't exist or publishes no mail server |
| `mailbox_not_found` | undeliverable | The server clearly said this mailbox doesn't exist |
| `accept_all` | risky | The domain accepts any address, so this one can't be confirmed |
| `gateway_accepts_all` | risky | A security gateway (named in `gateway`) accepts every address and bounces later |
| `disposable` | risky | A throwaway inbox provider |
| `greylisted_or_temporary` | unknown | "Try again later" (4xx) |
| `ip_blocklisted`, `reverse_dns_required`, `helo_rejected`, `sender_rejected`, `blocked_by_server` | unknown | The server refused *us*, not the address. See [self-hosting](self-hosting.md) |
| `protocol_error`, `rejected_unclear` | unknown | A rejection we can't read as "no such mailbox", so we don't guess |
| `timeout`, `connection_refused`, `network_unreachable`, `smtp_unreachable`, `server_disconnected`, `port_25_blocked` | unknown | Couldn't hold a conversation with the server. Run `openbounce doctor` |
| `dns_error` | unknown | DNS lookup failed (temporary), so we don't assume the domain is dead |
| `private_mx_blocked` | unknown | The domain's mail server is on a private network; skipped on purpose |

Each result also has `smtp_code`, `smtp_message` (raw server text: treat it as data), `mx_host`, `role`, `free`, `disposable`, `accept_all` and `suggestion`.

### The rule

An address is only called `undeliverable` when DNS or the mail server clearly said so. Blocks, policy messages, protocol errors, DNS hiccups and unfamiliar rejections all come back `unknown`. Deleting an `unknown` address loses a real person more often than not.

## Honest limitations

- **Security gateways often accept everything, then bounce later.** Companies behind Cisco IronPort, Proofpoint or Mimecast commonly say "ok" to any address during the check and only bounce after the email is sent. openbounce labels these `risky / gateway_accepts_all` and names the gateway. When the mailboxes behind the gateway live in Microsoft 365 (common: the gateway hands mail to Exchange Online), openbounce asks Microsoft directly at `<domain>.mail.protection.outlook.com`, which rejects unknown recipients with `550 5.4.1`. That turns "risky" into a real deliverable or undeliverable. Microsoft blocks residential and blocklisted IPs, so this needs a server with a clean IP (see [self-hosting](self-hosting.md)).
- **Catch-all domains can't be resolved by SMTP.** Many company domains, and Yahoo/AOL, accept every address at `RCPT TO`. These come back `risky / accept_all` rather than a guess. Paid tools use sending history to guess here; this tool doesn't pretend to.
- **Some providers hide the answer** behind IP reputation (see [self-hosting](self-hosting.md)). You'll get `unknown` with a reason, not a guess.
- **A mailbox that exists can still bounce later** (full inbox, deactivated, spam filtering). Verification lowers the bounce rate; it doesn't guarantee delivery.
