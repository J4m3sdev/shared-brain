# AGENTS.md (repo)

This repo is `shared-brain`: a starter Markdown vault (`vault-template/`), docs (`docs/`), and small stdlib-only Python tools (`tools/`) for a file-based shared memory used by many AI agents.

## Run checks

```sh
python3 tools/brain_validate.py vault-template --strict        # validate the template vault
python3 tools/brain_validate.py examples/vault-sample --strict  # validate the examples
python3 -m unittest discover -s tests                         # run tests
ruff check .                                                  # lint, if ruff is installed (CI runs it)
```

Bare `python3 -m unittest` discovers no tests in this layout.

## Rules

- Python 3.10+ standard library only. No third-party packages, no build step, no network access in tools or tests.
- Synthetic data only: the fictional org "Acme", people "Alex" and "Sam", agents such as `coder`, `chatbot`, `scheduler`, domain `example.test`, made-up uuids.
- Never commit real identifiers: no real names, email addresses, IP address literals, hostnames, tailnet names, MAC addresses, tokens, or keys. Tests that need such a value must build the string at runtime.
- Keep docs honest: do not describe planned features as if they exist.
- Keep it lean and readable.
