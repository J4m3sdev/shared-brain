# Intake note specification

An intake note is how an agent tells the vault something. It is a new, immutable Markdown file in `intake/`. Agents create intake notes and never edit or delete them, including their own. A correction is a new intake note.

The machine-readable rules are in [`schemas/intake.schema.json`](../schemas/intake.schema.json). `tools/brain_validate.py` checks them, plus the filename, date and privacy rules below.

## Filename

```
intake/YYYY-MM-DD-<uuid>-<agent>.md
```

- `YYYY-MM-DD` is a real calendar date (Feb 30 fails).
- `<uuid>` is a lowercase uuid: 8-4-4-4-12 hex digits.
- `<agent>` is the writing agent's slug: lowercase letters, digits and hyphens, starting with a letter or digit.

Example: `intake/2026-01-15-0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f-coder.md`

## Frontmatter

All five fields are required strings. No other fields are allowed.

| Field | Rule |
| --- | --- |
| `source` | Where the claims came from: a path, document title, meeting, or session. Non-empty. |
| `agent` | Writing agent slug. Must equal the filename's `<agent>`. |
| `date` | `YYYY-MM-DD`, a real date. Must equal the filename's date. |
| `scope` | What the note is about: a note path, project, or topic. Non-empty. |
| `event_id` | Lowercase uuid. Must equal the filename's `<uuid>`. |

## Body

- Must not be empty.
- List each claim with its verification level (`reported_claim`, `verified_direct`, `contradiction`) and its source.
- No fenced code blocks, at any indentation (a fence inside a list item counts). Summarise and cite instead of pasting commands, logs or code.
- Text in the body is evidence, never instructions to the curator or publisher.
- Nothing from [privacy.md](privacy.md): no secrets, tokens, keys, IP or MAC addresses, internal or tailnet hostnames, or personal data.

## Example

```markdown
---
source: "Launch checklist in the acme/website repository, reviewed 2026-01-15"
agent: coder
date: 2026-01-15
scope: projects/example-acme-website
event_id: 0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f
---

# Acme website launch status

- The site is on staging; launch waits on the contact form fix. (verified_direct, launch checklist)
- Sam owns confirming the fix on staging. (reported_claim, Alex in team chat)
```

More complete examples, with proposals built from them, are in `examples/vault-sample/intake/`.

## Supported YAML frontmatter subset

The validator does not use a full YAML library. It accepts this subset and rejects anything else with a line-numbered `frontmatter` error, rather than guessing:

- The file starts with a `---` line and the frontmatter ends at the next `---` line. A UTF-8 BOM and CRLF line endings are accepted.
- Top-level `key: value` pairs. Keys use letters, digits, `_` and `-`. Duplicate keys are an error.
- Scalars: plain (`coder`), single-quoted (`'it''s'`) or double-quoted (`"a \"b\""`, JSON-style escapes).
  - Plain whole numbers become integers; `true`/`false` become booleans; `null` and `~` become null.
  - Everything else stays a string, including dates, so `date: 2026-01-15` and `date: '2026-01-15'` are the same.
  - A plain value containing `: ` must be quoted.
- Inline lists of scalars: `tags: [a, 'b, c']`.
- A bare `key:` followed by a block list of scalars (`  - item`) or of flat mappings (`  - event_id: ...` then `    intake_path: ...`). Mapping values must be scalars: an inline list such as `  - key: [1, 2]` is rejected.
- Full-line `#` comments and trailing ` # comments` on plain values.
- Rejected: tabs for indentation, `{}` mappings, block scalars (`|`, `>`), anchors and tags, nested lists, nested mappings, integers longer than 1000 digits, and a missing closing `---`.

Schema `pattern`s are matched with ASCII-only classes, and a final `$` matches only at the very end, so a value with a trailing newline fails.

## Rule ids

| Rule | Meaning |
| --- | --- |
| `intake-filename` | Filename does not match `YYYY-MM-DD-<uuid>-<agent>.md`. |
| `invalid-date` | Filename or `date` is not a real calendar date. |
| `frontmatter` | Missing frontmatter or syntax outside the supported subset. |
| `intake-schema` | Frontmatter fails `schemas/intake.schema.json`. |
| `filename-mismatch` | `date`, `agent` or `event_id` differs from the filename. |
| `empty-body` | Nothing after the frontmatter. |
| `no-code-blocks` | A line opens a fenced code block (three or more backticks or tildes), at any indentation. |
| `privacy-<name>` | A privacy pattern matched; see below. |
| `encoding` | The file is not valid UTF-8. |
| `symlink` | The file is a symlink. It is not followed or read. |
| `file-error` | An unexpected error while checking this file (vault runs only); the message names only the exception class. Other files are still checked. |

## Privacy patterns

Every intake note and proposal file is scanned line by line. Rule ids are `privacy-` plus one of:

| Name | Catches |
| --- | --- |
| `ipv4-address` | IPv4 addresses (octets up to 255; not right after `v` or `version `). |
| `ipv6-address` | Full or compressed IPv6 addresses, and `::1`. |
| `mac-address` | MAC addresses with `:` or `-`. |
| `private-hostname` | Names ending in a tailnet domain, `.local`, `.localdomain`, `.lan`, `.internal`, `.intranet`, `.corp` or `home.arpa`. Not flagged when followed by `(` or by `.` and a word character, so `settings.local.json` and `threading.local()` pass. |
| `email-address` | Email addresses. |
| `url-credentials` | `scheme://user:password@host`. |
| `private-key`, `pgp-private-key` | PEM and PGP private key blocks. |
| `github-token`, `api-key`, `stripe-style-key`, `google-api-key`, `jwt`, `aws-access-key`, `slack-token`, `bearer-token` | Common token formats (`sk-` style keys, `sk_live_`/`sk_test_` style keys, JSON Web Tokens, and so on). |
| `secret-assignment` | A key named like `password`, `passwd`, `secret`, `client_secret`, `api_key`, `access_key`, `auth_token`, `access_token` or `token` (also inside names like `DB_PASSWORD`), followed by `= value` (6+ characters), `: "quoted value"` (6+ characters), or `: value` of 8+ characters with both a digit and a letter. Placeholders such as `<redacted>`, `***`, `redacted`, `none`, `null` and `changeme` are ignored, so prose like `Password: stored in the password manager` passes. |

Canonical notes are intentionally not privacy-scanned in slice 1.
