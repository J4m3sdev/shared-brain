# Contributing

Thanks for helping. Keep changes small and focused.

- Python 3.10+ standard library only; no dependencies, no build step.
- Use synthetic examples only (Acme, Alex, Sam, `example.test`). Never include real names, addresses, hostnames, tokens, or other real identifiers, including in tests; tests build privacy-looking strings at runtime. `.brain-privacy-allow` lists the few files that document the privacy patterns themselves; keep it minimal, with a reason on every entry.
- Before opening a pull request, run `python3 -m unittest discover -s tests`, `python3 tools/brain_validate.py vault-template --strict` and `python3 tools/brain_validate.py examples/vault-sample --strict`, `python3 tools/brain_lint_privacy.py`, and `ruff check .` if you have ruff. Bare `python3 -m unittest` discovers no tests in this layout. CI (one job) installs ruff 0.17.7, runs the lint, the privacy lint, tests, both validators, and a `tools/brain_new_intake.py --dry-run` and a `tools/brain_publish.py --dry-run` against `vault-template` on Python 3.12, then runs the tests again on Python 3.10. Each test step fails unless the output shows at least one test ran. The checkout step sets `persist-credentials: false`. Actions in the workflow are pinned to full commit SHAs (the tag is in a trailing comment); update both together.
- Tools live in `tools/` (`brain_validate.py`, `brain_new_intake.py`, `brain_publish.py`, `brain_lint_privacy.py` and `pre-commit-hook.sh`); tests in `tests/`, one `test_*.py` per area, with a test for every fix or feature. The agent skill is in `skill/`, the curator prompt and starter proposal in `curator/`; tests check that their examples and commands still validate.
- Examples folders (such as `examples/vault-sample/`) carry an empty `.brain-examples` marker at their root and hold nothing else there but `intake/` and an optional `README.md`; tests that build an examples folder must add the marker too.
- Docs describe what exists today; mark planned work as planned. Relative Markdown links (and `#anchors` into repo docs) must resolve: the docs-and-sync test in `tests/` checks every one, and runs the git-sync guide's agent script against a local bare repository.

By contributing you agree your work is released under the MIT license in `LICENSE`.
