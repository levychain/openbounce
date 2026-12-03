# Command line and Python

## Install

macOS and Linux, including agent sandboxes. Needs no `pip` or `python` command, and works where the system Python refuses installs (Homebrew, Debian, Ubuntu):

```bash
curl -fsSL https://raw.githubusercontent.com/levychain/openbounce/main/install.sh | sh
openbounce selftest      # checks everything works here: live checks, bounces, CSV, MCP
```

It uses `uv` if you have it, otherwise a private virtualenv in `~/.openbounce`, otherwise it fetches `uv` (which brings its own Python). It only writes to your home folder.

Already use uv? `uv tool install "openbounce[mcp] @ git+https://github.com/levychain/openbounce"`. Windows: `py -m venv %USERPROFILE%\.openbounce && %USERPROFILE%\.openbounce\Scripts\pip install "openbounce[mcp] @ git+https://github.com/levychain/openbounce"`.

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
