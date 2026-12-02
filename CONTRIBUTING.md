# Contributing

Issues and PRs welcome, especially provider-specific reply patterns that get misclassified. Include the `smtp_code` and `smtp_message`, not the address.

```bash
git clone https://github.com/levychain/openbounce && cd openbounce
uv venv && uv pip install -e ".[mcp,dev]"
.venv/bin/pytest      # offline; DNS and SMTP are faked
```
