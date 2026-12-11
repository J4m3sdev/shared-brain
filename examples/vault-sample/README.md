# vault-sample

A small, fully synthetic example of the intake flow for the fictional Acme website project:

- `intake/`: three intake notes written by three agents (`coder`, `chatbot`, `scheduler`).
- `intake/proposals/`: what a curator could propose from them.
  - `2026-01-16-acme-website-launch-status.md` (`auto_apply`): adds two verified, additive entries.
  - `2026-01-16-acme-website-next-step.md` (`review_hold`): rewrites existing text based on a reported claim, so a human must approve it.

Each `source_sha256` is the SHA-256 of the cited intake file's bytes, and `tests/test_examples.py` recomputes them. The operations target `projects/example-acme-website.md` in `vault-template/`, and their `expected_sha256` is that file's hash when the examples were written.

Validate with:

    python3 tools/brain_validate.py examples/vault-sample --strict
