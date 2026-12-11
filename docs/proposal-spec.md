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

`verification` is `reported_claim`, `verified_direct` or `contradiction`. The separator row must have exactly 7 cells, each like `---`, `:---`, `---:` or `:---:`. The table ends at the first line that is not a table row; pipe lines inside code fences are ignored. The `claim`, `source` and `disposition` cells must not be empty; other empty cells give a warning.

### `## Review Holds` (required when `mode: review_hold`)

Must not be empty. Explain what a human needs to approve and why.

### `## Operations` (required)

Exactly one fenced block tagged `json` (indented at most 3 spaces; a backtick fence line has no further backtick on it), holding `{"operations": [...]}` with at least one operation:

| `op` | Fields | Notes |
| --- | --- | --- |
| `create_file` | `path`, `expected_sha256: null`, `content` | The file must not exist yet. |
| `replace_once` | `path`, `expected_sha256`, `old_text`, `new_text` | `old_text` must appear exactly once. |
| `append_under_heading` | `path`, `expected_sha256`, `heading`, `text` | Appends at the end of that heading's section. |

`expected_sha256` is the 64-hex hash of the target file as the curator saw it, so the publisher can refuse stale edits. No other fields are allowed on an operation.

Every `path` must be vault-relative (no leading `/`, no drive letter), with no `..`, empty or `.` segments. It must also not contain:

- control characters (including newline and carriage return), bidi and other Unicode format characters, lone surrogates, line or paragraph separators, or any space other than the ASCII space;
- `:` or any of `? * " < > |`;
- a segment that ends with a space or a dot, starts with `.` (no dot-files or dot-folders), or is a Windows reserved name (`CON`, `PRN`, `AUX`, `NUL`, `COM1` to `COM9`, `LPT1` to `LPT9`, any case, with or without an extension);
- a segment longer than 255 UTF-8 bytes, or more than 1024 bytes in total.

When the vault has `_meta/publisher-config.json`:

- The path must not match the `deny` list. A folder entry such as `intake/` denies the folder itself and everything below it.
- The path must be a file below a `writable_roots` folder entry (never the folder itself, so `projects` and `projects/` are rejected), or exactly equal to a file entry such as `Current State.md`.
- Matching ignores case.

Proposal operations can never target `intake/` or anything on the `deny` list. Separately, the publisher itself writes exactly one generated file there, `intake/RECEIPTS.md` (listed under `publisher_generated`).

When the vault root is known, a path that passes through a symlink, resolves outside the vault, or cannot be checked safely on the file system is rejected as well.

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
| `source-event-path` | An `intake_path` is longer than 1024 bytes, has a segment over 255 bytes, or could not be checked safely on the file system. |
| `symlink` | An `intake_path` is a symlink (not followed), or (single-file mode) the proposal file or its `intake/` or `proposals/` folder is a symlink. |
| `missing-section` | A required section is missing. |
| `duplicate-section` | A section heading appears twice. |
| `claims-table` | Claims table missing, wrong columns, bad separator row, no rows, wrong cell count, or bad verification level. |
| `claims-empty-cell` | Error when a `claim`, `source` or `disposition` cell is empty; warning for any other empty cell. |
| `review-holds` | `## Review Holds` is empty in `review_hold` mode. |
| `operations-block` | Not exactly one `json` block, or an unclosed fence. |
| `operations-json` | The block is not valid JSON (reported at the failing line), or is too deeply nested to parse. |
| `operations-schema` | The JSON fails `$defs.operations`. |
| `op-path` | Breaks any of the path rules above (absolute, `..`, empty or `.` segment, forbidden character, trailing space or dot, dot-file or dot-folder, Windows reserved name, or too long). |
| `op-denied` | Path matches the config `deny` list. |
| `op-not-writable` | Path is not a file below a writable folder or an exact writable file, or names a writable folder itself. |
| `op-symlink` | With a known vault root: the path passes through a symlink, resolves outside the vault, or could not be checked safely. |
| `privacy-<name>` | A privacy pattern matched anywhere in the proposal file, or in a decoded string value of an operation (same patterns as [intake notes](intake-spec.md#privacy-patterns)). |

## Vault-level rules

When you run the validator on a whole vault, it also checks the notes outside `intake/`:

| Rule | Meaning |
| --- | --- |
| `note-frontmatter` | A note in a canonical folder lacks `title`, `date`, `type` or `category`. |
| `note-date` | A note's `date` is not a real `YYYY-MM-DD` date. |
| `note-category` | `category` does not match the note's folder. |
| `index-type` | An `_index/*.md` file lacks `type: index`. |
| `template-frontmatter` | A template lacks frontmatter or a `type` field. Placeholders and links in templates are not checked. |
| `broken-link` | A `[[wiki link]]` does not resolve to a vault file. Targets are vault-relative and case-sensitive, with or without `.md`; `\|text` and `#heading` parts are ignored, and so are links in inline code, fenced code blocks at any indentation (a fence line is three or more backticks with no further backtick on that line, or three or more tildes followed by at most one word), and indented code blocks. Intake and proposal bodies are not link-checked. |
| `intake-layout` | Warning: a non-Markdown file anywhere under `intake/` (except `.gitkeep`; it is not read), or a Markdown file in an unexpected place under `intake/`. |
| `config-json` | `_meta/publisher-config.json` exists but is not a regular file, cannot be read, is not UTF-8, is not valid JSON (or too deeply nested), is not a JSON object, is missing `writable_roots`, or has a `writable_roots` or `deny` that is not a list of non-empty strings. In every one of these cases, and when the config or `_meta/` is a symlink (reported as `symlink`, never read), the config fails closed: nothing is writable, so every operation gets `op-not-writable`. Only a vault with no config file at all skips the deny and writable checks. `"writable_roots": []` is valid and also means nothing is writable. |
| `encoding` | A Markdown file is not valid UTF-8. |
| `file-too-large` | A Markdown file or the config is larger than 1 MiB (1048576 bytes). At most 1 MiB plus one byte is read and nothing else is checked; for the config, it fails closed. |
| `line-too-long` | A line in a Markdown file or the config is longer than 20000 characters. The line is skipped by the privacy scan and the link check, and the error fails the run; for the config, it fails closed. |
| `symlink` | A file or folder in the vault is a symlink (including `_meta/` or the config). It is reported once, not followed or read; broken links and loops are harmless. |
| `file-error` | An unexpected error while checking one file. The message names only the exception class; the rest of the vault is still checked. |

A folder that contains only `intake/` (with `intake/proposals/`) is treated as an examples folder, and only its intake notes and proposals are checked.

## Examples

`examples/vault-sample/` uses that layout. It has three intake notes from the `coder`, `chatbot` and `scheduler` agents and two proposals built from them: an `auto_apply` one that adds verified entries and a `review_hold` one that rewrites text based on a reported claim. Each `source_sha256` is the hash of the intake file's bytes, and `tests/test_examples.py` recomputes them so they cannot drift. `.gitattributes` pins LF line endings under `examples/`, `vault-template/` and `schemas/` so the hashes hold on every OS. The tests also check that each operation's `expected_sha256` matches the current `vault-template/projects/example-acme-website.md`.

## Command line

```sh
python3 tools/brain_validate.py <vault-or-file> [--strict] [--format text|json]
```

Output is sorted `path:line: [rule-id] message`, with warnings marked `warning:`. The exit code is `0` when there are no errors, `1` when there are findings (warnings only count with `--strict`), and `2` for usage or internal errors. A single file is checked as an intake note if its folder is `intake/`, or as a proposal if its folder is `proposals/` (a `README.md` there is not a proposal). A non-UTF-8 file gives an `encoding` finding (exit 1). Config findings in single-file mode are shown with the vault root in front, as in vault runs.

Symlinks are never followed. The path you pass is checked before anything else: if it is a symlink (to a file or folder, broken, or looping, including a vault root that is a symlink), the result is a single `symlink` finding and exit 1. A single file whose `intake/` or `intake/proposals/` folder is a symlink gives a `symlink` finding as well.
