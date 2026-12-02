# Command line and Python

## Install

```bash
pip install "openbounce[mcp] @ git+https://github.com/levychain/openbounce"
```

or with [uv](https://docs.astral.sh/uv/):

```bash
uv tool install "openbounce[mcp] @ git+https://github.com/levychain/openbounce"
```

Python 3.10+. The only required dependency is `dnspython`; `[mcp]` adds the MCP server.

```bash
openbounce doctor        # can this machine reach mail servers on port 25?
```

## Command line

```bash
# One or more addresses (exit code 0 only if all are deliverable)
openbounce check someone@example.com
openbounce check --json a@example.com b@example.org

# A whole CSV. Resumable: rerun the same command to pick up where it stopped.
openbounce csv contacts.csv -o verified.csv --column email --workers 8 --delay 0.5

# Later (an hour is good): check only the addresses that came back unknown again
openbounce csv contacts.csv -o verified.csv --retry-unknown

# Retry greylisted addresses once, 60 seconds later, within the same run
openbounce csv contacts.csv -o verified.csv --retry-greylist 60

# Syntax + DNS + lists only (no port 25 needed)
openbounce csv contacts.csv -o verified.csv --no-smtp

# Pull the latest disposable-domain list (10,000+ domains, CC0) into ~/.config/openbounce
openbounce update-lists
```

`--workers` is how many domains are checked at once. Addresses on one domain are checked with `--delay` seconds between them; a domain with 40+ addresses gets `--per-domain` parallel connections (default 2). That keeps big providers from throttling you.

Ctrl-C stops right away and keeps everything finished so far. Run the same command again to resume. The CSV can be UTF-8, UTF-16 or Windows-1252 (Excel exports), and the output never overwrites your input.

## Python

```python
from openbounce import Verifier, verify_many

v = Verifier()                       # reuse it: DNS and catch-all results are cached
r = v.verify("someone@example.com")
print(r.result, r.reason, r.suggestion)

for r in verify_many(["a@x.com", "b@y.com"], verifier=v, workers=8):
    print(r.email, r.result)
```
