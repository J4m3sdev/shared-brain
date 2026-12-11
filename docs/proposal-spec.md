# Proposal specification

A proposal is written by the curator agent after it checks intake notes. It says exactly which vault changes to make and why. The publisher (planned for slice 3) is the only thing that applies proposals; nothing applies them yet.

The frontmatter rules and the operations format are in [`schemas/proposal.schema.json`](../schemas/proposal.schema.json) (`$defs.operations` covers the JSON block). `tools/brain_validate.py` checks them, plus the section and path rules below.

## Filename

```
intake/proposals/YYYY-MM-DD-<proposal_id>.md
```

The date must be a real date and `<proposal_id>` must equal the `proposal_id` field.

## Frontmatter

Uses the YAML subset described in [intake-spec.md](intake-spec.md#supported-yaml-frontmatter-subset). No other fields are allowed.

| Field | Rule |
| --- | --- |
| `schema_version` | The integer `1`. |
| `proposal_id` | Slug: lowercase letters, digits and hyphens. |
| `created_at` | ISO 8601 date-time with seconds and an offset (`Z` or `+HH:MM`), for example `2026-01-15T10:00:00+00:00`. Must be a real date-time. |
| `created_by` | Slug of the agent that wrote the proposal, usually `curator`. |
| `mode` | `auto_apply` or `review_hold`. |
| `status` | `pending`, `applied`, `held` or `rejected`. |
| `source_events` | At least one item, each with `event_id` (lowercase uuid), `intake_path` (`intake/<intake filename>`), and `source_sha256` (64 lowercase hex: the hash of the intake file as the curator read it). |

```yaml
source_events:
  - event_id: 0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f
    intake_path: intake/2026-01-15-0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f-coder.md
    source_sha256: 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08
```

## Body sections

### `## Claims & Provenance` (required)

A Markdown table with exactly these columns, in this order, and at least one row:

| claim | verification | source | learned_on | true_as_of | quote | disposition |
| --- | --- | --- | --- | --- | --- | --- |
| Launch waits on the contact form fix | verified_direct | launch checklist | 2026-01-15 | 2026-01-15 | "blocked on contact form" | apply |

`verification` is `reported_claim`, `verified_direct` or `contradiction`.

### `## Review Holds` (required when `mode: review_hold`)

Must not be empty. Explain what a human needs to approve and why.

### `## Operations` (required)

Exactly one fenced block tagged `json`, holding `{"operations": [...]}` with at least one operation:

| `op` | Fields | Notes |
| --- | --- | --- |
| `create_file` | `path`, `expected_sha256: null`, `content` | The file must not exist yet. |
| `replace_once` | `path`, `expected_sha256`, `old_text`, `new_text` | `old_text` must appear exactly once. |
| `append_under_heading` | `path`, `expected_sha256`, `heading`, `text` | Appends at the end of that heading's section. |

`expected_sha256` is the 64-hex hash of the target file as the curator saw it, so the publisher can refuse stale edits. No other fields are allowed on an operation.

Every `path` must be vault-relative (no leading `/`, no drive letter), with no `..`, empty or `.` segments. When the vault has `_meta/publisher-config.json`, the path must not match its `deny` list and must sit under its `writable_roots`. Matching ignores case.

## Rule ids

| Rule | Meaning |
| --- | --- |
| `proposal-filename` | Filename does not match `YYYY-MM-DD-<proposal_id>.md`. |
| `invalid-date` | Filename date is not a real calendar date. |
| `invalid-datetime` | `created_at` is not a real date-time with an offset. |
| `frontmatter` | Missing frontmatter or syntax outside the supported subset. |
| `proposal-schema` | Frontmatter fails `schemas/proposal.schema.json`. |
| `filename-mismatch` | `proposal_id` differs from the filename. |
| `source-event-mismatch` | An `event_id` differs from the uuid in its `intake_path`. |
| `source-event-missing` | Warning: the `intake_path` file is not in the vault. |
| `missing-section` | A required section is missing. |
| `duplicate-section` | A section heading appears twice. |
| `claims-table` | Claims table missing, wrong columns, no rows, wrong cell count, or bad verification level. |
| `review-holds` | `## Review Holds` is empty in `review_hold` mode. |
| `operations-block` | Not exactly one `json` block, or an unclosed fence. |
| `operations-json` | The block is not valid JSON (reported at the failing line). |
| `operations-schema` | The JSON fails `$defs.operations`. |
| `op-path` | Absolute path, `..`, or empty segment. |
| `op-denied` | Path matches the config `deny` list. |
| `op-not-writable` | Path is outside the config `writable_roots`. |

## Vault-level rules

When you run the validator on a whole vault, it also checks the notes outside `intake/`:

| Rule | Meaning |
| --- | --- |
| `note-frontmatter` | A note in a canonical folder lacks `title`, `date`, `type` or `category`. |
| `note-date` | A note's `date` is not a real `YYYY-MM-DD` date. |
| `note-category` | `category` does not match the note's folder. |
| `index-type` | An `_index/*.md` file lacks `type: index`. |
| `template-frontmatter` | A template lacks frontmatter or a `type` field. Placeholders and links in templates are not checked. |
| `broken-link` | A `[[wiki link]]` does not resolve to a vault file. Targets are vault-relative and case-sensitive, with or without `.md`; `\|text` and `#heading` parts are ignored, and so are links in code. Intake and proposal bodies are not link-checked. |
| `intake-layout` | Warning: a file in an unexpected place under `intake/`. |
| `config-json` | `_meta/publisher-config.json` is not a valid JSON object. |
| `encoding` | A Markdown file is not valid UTF-8. |

A folder that contains only `intake/` (with `intake/proposals/`) is treated as an examples folder, and only its intake notes and proposals are checked.

## Examples

`examples/vault-sample/` uses that layout. It has three intake notes from the `coder`, `chatbot` and `scheduler` agents and two proposals built from them: an `auto_apply` one that adds verified entries and a `review_hold` one that rewrites text based on a reported claim. Each `source_sha256` is the hash of the intake file's bytes, and `tests/test_examples.py` recomputes them so they cannot drift. `.gitattributes` pins LF line endings under `examples/` so the hashes hold on every OS.

## Command line

```sh
python3 tools/brain_validate.py <vault-or-file> [--strict] [--format text|json]
```

Output is sorted `path:line: [rule-id] message`, with warnings marked `warning:`. The exit code is `0` when there are no errors, `1` when there are findings (warnings only count with `--strict`), and `2` for usage or internal errors. A single file is checked as an intake note if its folder is `intake/`, or as a proposal if its folder is `proposals/`.
