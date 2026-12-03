# HTTP API

For agents that can't reach port 25 (Grok, ChatGPT, Claude on the web), see [hosted mode](hosted.md): the same API plus remote MCP at `/mcp`, a plain-text guide at `/`, and per-IP daily limits.


```bash
OPENBOUNCE_API_KEY=change-me openbounce serve --host 0.0.0.0 --port 8025
```

```bash
curl -H "Authorization: Bearer change-me" "http://localhost:8025/verify?email=someone@example.com"

curl -H "Authorization: Bearer change-me" -H "Content-Type: application/json" \
  -d '{"emails": ["a@example.com", "b@example.org"]}' http://localhost:8025/verify
```

`GET /health` needs no key. Listening on anything other than localhost without `OPENBOUNCE_API_KEY` is refused (pass `--insecure` only on a private network you control). Mail servers on private or loopback IPs are skipped, so the API can't be used to probe your network. Each SMTP conversation is capped at 30 seconds, idle clients are dropped after 15, and at most 64 connections are served at once. Batches are capped at 100 (`OPENBOUNCE_MAX_BATCH`). Addresses are never logged.

### Docker

```bash
docker build -t openbounce .
docker run -p 8025:8025 -e OPENBOUNCE_API_KEY=change-me -e OPENBOUNCE_HELO=verify.yourdomain.com openbounce
```
