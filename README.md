<img width="100%" alt="openbounce: verify emails for free, let your agent do it" src="https://raw.githubusercontent.com/levychain/openbounce/main/assets/hero.png" />

# openbounce

A free, open-source email checker your agent can run. Find the addresses that will bounce before you hit send, without paying per email and without sending anything. Think ZeroBounce or NeverBounce, minus the bill.

I'm building more free tools for agents in public. Follow along:

[Follow @levychain on X](https://x.com/levychain) · [Subscribe to the newsletter](https://substack.com/@levychain)

## Install

```bash
npx skills@latest add levychain/openbounce
```

Or, in Claude Code, install it as a plugin. That also adds the MCP server:

```
/plugin marketplace add levychain/openbounce
/plugin install openbounce@levychain
```

Then just ask: *"Verify the emails in leads.csv and drop anything that will bounce."*

Using Cursor, Codex, Windsurf or Claude Desktop? Add the [MCP server](https://github.com/levychain/openbounce/blob/main/docs/mcp.md) with one config block. Prefer the terminal? `curl -fsSL https://raw.githubusercontent.com/levychain/openbounce/main/install.sh | sh`, then `openbounce check you@example.com` ([CLI docs](https://github.com/levychain/openbounce/blob/main/docs/cli.md)).

## Why use it?

Bounces are expensive, and checking for them shouldn't be

Every bounce chips at your sender reputation. Enough of them and your emails start landing in spam for everyone, including the people who wanted them. So you verify before a big send.

Paid verifiers like ZeroBounce and NeverBounce charge for every address you check (ZeroBounce's smallest package is $39 for 2,000 emails), and that adds up fast on a real list. I used to pay about $2,000 every time I cleaned my 100k list. For months now I've done it for free instead, because mail servers will answer the question for nothing.

That's all verification is. openbounce looks up the domain's mail server, asks it "would you accept mail for this address?", and hangs up before anything is sent. It also does the parts that keep the answer honest: it detects domains that say yes to everything, flags throwaway inboxes, and catches typos like `gmail.con`.

The skills teach your agent how to read the answers, which matters more than it sounds. An agent left alone will happily delete every `unknown` address, and that's how you lose real subscribers.

## Reference

- **[verify-emails](https://github.com/levychain/openbounce/blob/main/skills/verify-emails/SKILL.md)** checks one address or a few hundred, explains each result in plain words, and suggests fixes for typos.
- **[openbounce](https://github.com/levychain/openbounce/blob/main/skills/openbounce/SKILL.md)** (`/openbounce leads.csv`) turns messy exports from HubSpot, Mailchimp, Substack, Beehiiv and others into one send-ready CSV, plus a `removed.csv` that says why each address went.
- **[ask-openbounce](https://github.com/levychain/openbounce/blob/main/skills/ask-openbounce/SKILL.md)** handles setup and troubleshooting: connecting agents, running it on a $5 server, and what to do when everything comes back `unknown`.

Every result is one of four:

| | |
| --- | --- |
| `deliverable` | The mail server confirmed the mailbox exists |
| `undeliverable` | Dead domain, bad syntax, or no such mailbox |
| `risky` | The domain accepts every address (often a security gateway that bounces later), or it's a throwaway inbox |
| `unknown` | The server wouldn't answer, so retry later. Never treat it as bad |

## Works inside Grok, ChatGPT and other agent sandboxes

Most agent sandboxes block port 25, the door mail servers answer on. openbounce notices in seconds instead of timing out, still catches everything DNS can (dead domains, typos, throwaway inboxes, security gateways), and reads the bounce emails you already have to tell you which mailboxes are dead:

```bash
pbpaste | openbounce bounce
```

It all runs on the user's own machine, for free. Every edge case it handles is in [edge cases](https://github.com/levychain/openbounce/blob/main/docs/edge-cases.md). Want live mailbox checks from a sandbox? Run your own openbounce server where port 25 works: [hosted mode](https://github.com/levychain/openbounce/blob/main/docs/hosted.md).

## One thing to know

Mail servers only talk on port 25, and they're picky about who they talk to. From a laptop on home internet, Gmail and most company domains answer fine, but Outlook and Yahoo often refuse. For clean answers everywhere, run it on a small server. [Self-hosting](https://github.com/levychain/openbounce/blob/main/docs/self-hosting.md) walks through it in about 10 minutes. Run `openbounce doctor` to check your machine.

## Docs

[How it works](https://github.com/levychain/openbounce/blob/main/docs/how-it-works.md) · [Edge cases](https://github.com/levychain/openbounce/blob/main/docs/edge-cases.md) · [Hosted mode](https://github.com/levychain/openbounce/blob/main/docs/hosted.md) · [CLI and Python](https://github.com/levychain/openbounce/blob/main/docs/cli.md) · [MCP server](https://github.com/levychain/openbounce/blob/main/docs/mcp.md) · [HTTP API](https://github.com/levychain/openbounce/blob/main/docs/api.md) · [Self-hosting](https://github.com/levychain/openbounce/blob/main/docs/self-hosting.md) · [Contributing](https://github.com/levychain/openbounce/blob/main/CONTRIBUTING.md)

MIT licensed. Use it, fork it, ship it.
