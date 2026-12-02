# Self-hosting: port 25 and IP reputation

Mailbox checks (step 3) have to reach mail servers on **outbound port 25**. Where you run openbounce decides how good the answers are:

- **AWS, GCP and Azure block port 25, and so do many home ISPs.** If yours does, everything comes back `unknown` (`port_25_blocked` after a few tries). Run `openbounce doctor` to check. Many home connections do allow it.
- **Residential IPs are often on Spamhaus blocklists**, and Microsoft (Outlook/Hotmail/365) and Yahoo refuse them. You'll see `ip_blocklisted` or `reverse_dns_required`. Gmail and most company servers still answer.
- **For good results everywhere, run it on a small VPS** whose provider allows port 25 (Hetzner, OVH, Vultr and others, sometimes after a support ticket). Give it:
  - a hostname you own, set as `OPENBOUNCE_HELO` (e.g. `verify.yourdomain.com`)
  - an A record for that hostname pointing to the server's IP
  - reverse DNS (PTR) for the IP pointing back to the hostname
  - optionally, `OPENBOUNCE_FROM=verify@yourdomain.com` (the default is the empty sender `<>`)

With no port 25 at all, `--no-smtp` still runs syntax, DNS, disposable, role and typo checks, which catch a large share of bad addresses.

Be a good citizen: keep the per-domain delay on, don't verify lists you scraped, and don't run this as an open public service without API keys and rate limits.

## Configuration

| Env var | Default | Purpose |
|---|---|---|
| `OPENBOUNCE_HELO` | machine FQDN, else `localhost` | Name sent in `EHLO`; should match your server's reverse DNS |
| `OPENBOUNCE_FROM` | empty (`<>`) | `MAIL FROM` address |
| `OPENBOUNCE_TIMEOUT` | `10` | Seconds per network step |
| `OPENBOUNCE_SMTP_PORT` | `25` | Only change for testing |
| `OPENBOUNCE_API_KEY` | none | Required bearer token for the HTTP API |
| `OPENBOUNCE_MAX_BATCH` | `100` | Max addresses per HTTP batch request |
| `OPENBOUNCE_DISPOSABLE_FILE` | none | Extra disposable domains, one per line |
| `OPENBOUNCE_SESSION_TIMEOUT` | `30` | Hard cap in seconds on one SMTP conversation |
| `OPENBOUNCE_ALLOW_PRIVATE_MX` | off | Allow mail servers on private/loopback IPs (off so a public API can't probe your network) |
| `OPENBOUNCE_MAX_CONNECTIONS` | `64` | Max simultaneous HTTP API connections |
