# Running openbounce on a server

The goal: a machine that can reach mail servers on port 25 with an IP they trust. Total cost is usually $4–6/month.

## 1. Pick a provider that allows port 25

AWS, Google Cloud and Azure block outbound port 25 by default. Providers that allow it, sometimes after a short support ticket or after your first invoice: Hetzner, OVH, Vultr, Linode/Akamai, DigitalOcean (on request). Check the provider's current policy; these change.

Smallest instance is plenty.

## 2. Name the server

Using a domain you own, e.g. `verify.yourdomain.com`:

1. **A record**: `verify.yourdomain.com → <server IP>` (at your DNS host).
2. **Reverse DNS (PTR)**: `<server IP> → verify.yourdomain.com` (in the VPS provider's panel, usually under networking or IPs).
3. Wait a few minutes, then check both match:

```bash
dig +short verify.yourdomain.com
dig +short -x <server IP>
```

## 3. Check the IP's reputation

Look the IP up at https://check.spamhaus.org. If it's listed, request removal or ask the provider for a different IP before you start.

## 4. Install and test

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
curl -fsSL https://raw.githubusercontent.com/levychain/openbounce/main/install.sh | sh
export OPENBOUNCE_HELO=verify.yourdomain.com
export OPENBOUNCE_FROM=verify@yourdomain.com
openbounce doctor
openbounce check someone@outlook.com
```

## 5. Optional: run the HTTP API

```bash
docker build -t openbounce .
docker run -d --restart unless-stopped -p 8025:8025 \
  -e OPENBOUNCE_API_KEY=$(openssl rand -hex 24) \
  -e OPENBOUNCE_HELO=verify.yourdomain.com \
  -e OPENBOUNCE_FROM=verify@yourdomain.com \
  openbounce
```

Always set `OPENBOUNCE_API_KEY` on a public server, and put it behind HTTPS (Caddy or a Cloudflare tunnel) before sending keys over the internet.

## Keep the IP clean

- Keep the per-domain delay on (default 0.5s); don't raise `--workers` past ~16.
- Only verify lists people opted into.
- If Microsoft starts answering `ip_blocklisted`, slow down for a day.
