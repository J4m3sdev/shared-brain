# Security

Please report vulnerabilities privately, using the repository host's private vulnerability reporting feature, rather than opening a public issue.

- Never paste secrets, tokens, keys, private addresses, hostnames, or personal data into issues, pull requests, or example vaults.
- If you accidentally committed a secret to your own vault, rotate it first; removing it from history is not enough.
- Before pushing, run `python3 tools/brain_lint_privacy.py` (CI runs it too). Keep terms that must never be committed, such as real names or hostnames, in the git-ignored `.brain-privacy-deny.local`, and consider the opt-in pre-commit hook. See [docs/privacy.md](docs/privacy.md#privacy-lint).
