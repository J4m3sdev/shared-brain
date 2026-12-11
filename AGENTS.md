# AGENTS.md (repo)

This repo is `shared-brain`: a starter Markdown vault (`vault-template/`), docs (`docs/`), and small stdlib-only Python tools (`tools/`) for a file-based shared memory used by many AI agents.

## Layout

- `tools/brain_validate.py`: the validator. `tools/brain_new_intake.py`: writes one intake note, create-only, refusing anything the validator would flag. `tools/brain_publish.py`: the publisher, the only writer of canonical notes. `tools/brain_lint_privacy.py`: the repo privacy lint (`tools/pre-commit-hook.sh` runs it on staged files).
- `skill/`: the portable agent skill (`skill/brain/SKILL.md`) and per-host setup notes. `curator/`: the curator prompt and checklist (`CURATOR.md`) and a starter proposal.
- `docs/`: concepts, the intake, proposal, publisher and privacy specs, and the guides `setup-obsidian-sync.md` (recommended sync), `setup-git-sync.md` (private git remote) and `agent-hosts.md`.
- `schemas/`, `vault-template/`, `examples/vault-sample/`, and `tests/` (one `test_*.py` per area; `tests/_util.py` puts `tools/` on the import path; a docs-and-sync test checks every relative Markdown link and runs a local git-sync round trip).

## Run checks

```sh
python3 tools/brain_validate.py vault-template --strict        # validate the template vault
python3 tools/brain_validate.py examples/vault-sample --strict  # validate the examples
python3 -m unittest discover -s tests                         # run tests
python3 tools/brain_lint_privacy.py                           # privacy lint of tracked files
python3 tools/brain_publish.py --vault vault-template --dry-run  # publisher smoke test
ruff check .                                                  # lint, if ruff is installed (CI runs it)
```

Bare `python3 -m unittest` discovers no tests in this layout.

## Rules

- Python 3.10+ standard library only. No third-party packages, no build step, no network access in tools or tests.
- Synthetic data only: the fictional org "Acme", people "Alex" and "Sam", agents such as `coder`, `chatbot`, `scheduler`, domain `example.test`, made-up uuids.
- Never commit real identifiers: no real names, email addresses, IP address literals, hostnames, tailnet names, MAC addresses, tokens, or keys. Tests that need such a value must build the string at runtime.
- Keep docs honest: do not describe planned features as if they exist.
- Keep it lean and readable.
