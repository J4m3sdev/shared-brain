# Contributing

Thanks for helping. Keep changes small and focused.

- Python 3.10+ standard library only; no dependencies, no build step.
- Use synthetic examples only (Acme, Alex, Sam, `example.test`). Never include real names, addresses, hostnames, tokens, or other real identifiers, including in tests.
- Before opening a pull request, run `python3 -m unittest discover -s tests`, `python3 tools/brain_validate.py vault-template --strict` and `python3 tools/brain_validate.py examples/vault-sample --strict`, and `ruff check .` if you have ruff. Bare `python3 -m unittest` discovers no tests in this layout. CI (one job) installs ruff 0.17.7, runs the lint, tests and both validators on Python 3.12, then runs the tests again on Python 3.10. Each test step fails unless the output shows at least one test ran. The checkout step sets `persist-credentials: false`. Actions in the workflow are pinned to full commit SHAs (the tag is in a trailing comment); update both together.
- Docs describe what exists today; mark planned work as planned.

By contributing you agree your work is released under the MIT license in `LICENSE`.
