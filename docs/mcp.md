# MCP server

**Claude Code:** the plugin installs the MCP server and the skills together:

```
/plugin marketplace add levychain/openbounce
/plugin install openbounce@levychain
```

**Everything else:**

Add this to your MCP client config (Claude Desktop, Claude Code, Cursor, Windsurf, and others):

```json
{
  "mcpServers": {
    "openbounce": {
      "command": "uvx",
      "args": ["--from", "openbounce[mcp] @ git+https://github.com/levychain/openbounce", "openbounce", "mcp"]
    }
  }
}
```

Claude Code, in one line:

```bash
claude mcp add openbounce -- uvx --from "openbounce[mcp] @ git+https://github.com/levychain/openbounce" openbounce mcp
```

No uv? Install with `curl -fsSL https://raw.githubusercontent.com/levychain/openbounce/main/install.sh | sh`, then use `"command": "~/.local/bin/openbounce", "args": ["mcp"]` (full path; some apps don't expand `~`), or:

```bash
claude mcp add openbounce -- ~/.local/bin/openbounce mcp
```

Tools:

- **`verify_email(email)`** returns one result
- **`verify_emails(emails)`** takes up to 500 addresses (deduped, rate-limited per domain) and returns a `summary` count plus `results`

Then just ask: *"Verify these 40 leads before I add them to the campaign and drop anything undeliverable."*

To pass settings, add `"env": {"OPENBOUNCE_HELO": "verify.yourdomain.com"}` to the server entry.
