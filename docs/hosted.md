# Use openbounce from any agent (hosted mode)

openbounce has to talk to mail servers on port 25. Most agent sandboxes block that: Grok, ChatGPT, Claude on the web, Codex cloud, Replit, many CI runners and AWS/GCP/Azure. Run there, every address comes back `unknown` and `openbounce check` tells you port 25 looks blocked.

The fix: run **one** openbounce server somewhere port 25 works, and point every agent at it over normal HTTPS.

```
agent (no port 25) ──HTTPS──> openbounce server (port 25 open) ──SMTP──> mail servers
```

## 1. Run the server

On a machine where `openbounce doctor` says OK (a $5 VPS, see [self-hosting](self-hosting.md), or a home connection that allows port 25):

```bash
curl -fsSL https://raw.githubusercontent.com/levychain/openbounce/main/install.sh | sh
OPENBOUNCE_API_KEY=$(openssl rand -hex 24) openbounce serve --host 0.0.0.0 --port 8025
```

Or with no key and a daily limit per caller IP, for a public endpoint:

```bash
openbounce serve --host 0.0.0.0 --port 8025 --public 100 --trust-proxy
```

Put HTTPS in front of it: a Cloudflare Tunnel needs no open ports (`cloudflared tunnel --url http://localhost:8025`), or use Caddy. Use `--trust-proxy` only behind Cloudflare or your own proxy, so the per-IP limit sees the real caller.

One server gives you:

| Path | For |
|---|---|
| `GET /` | A plain-text guide. Agents that can only fetch a URL read this and know what to do |
| `GET /verify?email=…` | Any agent or bot that can make a web request (Grok, ChatGPT, n8n, Zapier, curl) |
| `POST /verify` | Lists: `{"emails": [...]}`, up to 100 per call |
| `POST /mcp` | Remote MCP (streamable HTTP) for Claude.ai custom connectors, Cursor, Claude Code and other MCP clients |

The key goes in `Authorization: Bearer <key>`, `X-API-Key: <key>`, or `?key=<key>` for tools that can only paste a URL.

## 2. Point agents at it

**Bots that browse or call URLs (Grok, ChatGPT, custom GPTs, Make, n8n):**

```
https://YOUR-SERVER/verify?email=someone@example.com&key=YOUR_KEY
```

Tell the agent: "Check emails with this URL before sending. Read https://YOUR-SERVER/ for how to read the results."

**MCP clients (Claude.ai connectors, Claude Code, Cursor):** add a remote MCP server at `https://YOUR-SERVER/mcp` with header `Authorization: Bearer YOUR_KEY`.

```bash
claude mcp add --transport http openbounce https://YOUR-SERVER/mcp --header "Authorization: Bearer YOUR_KEY"
```

**The openbounce CLI, skills and local MCP server inside a sandbox:** set two variables and everything works the same, just routed through your server:

```bash
export OPENBOUNCE_API_URL=https://YOUR-SERVER
export OPENBOUNCE_API_KEY=YOUR_KEY
openbounce check someone@example.com
```

## Security gateways (why some companies can't be checked)

Companies behind Proofpoint, Cisco IronPort, Mimecast and similar gateways answer "ok" for every address during the check, then bounce unknown ones after the email is sent. openbounce labels these `risky / gateway_accepts_all` and names the gateway in `gateway`. If the domain's mailboxes are in Microsoft 365, openbounce then asks Microsoft directly, which gives a real yes or no. That only works from a clean IP, which is one more reason to host on a proper server rather than a home connection.
