# Proposal specification

A proposal is written by the curator agent after it checks intake notes. It says exactly which vault changes to make and why. The publisher, `tools/brain_publish.py` ([publisher.md](publisher.md)), is the only thing that applies proposals. It sets a proposal's `status` to `applied`, `held` or `rejected` as it processes it; nothing else edits a proposal once it is written.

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
| `created_at` | ISO 8601 date-time with seconds and an offset (`Z` or `+HH:MM`), for example `2026-01-15T10:00:00+00:00`. Must be a real date-time; the offset's hours must be 23 or less and its minutes 59 or less (`+00:60` fails, `+05:30` passes). |
| `created_by` | Slug of the agent that wrote the proposal, usually `curator`. |
| `mode` | `auto_apply` or `review_hold`. |
| `status` | `pending`, `applied`, `held` or `rejected`. |
| `source_events` | At least one item, each with `event_id` (lowercase uuid), `intake_path` (`intake/<intake filename>`), and `source_sha256` (64 lowercase hex: the hash of the intake file as the curator read it). When the vault root is known, the cited file must exist with exactly that hash and carry the same `event_id` in its frontmatter. |

```yaml
source_events:
  - event_id: 0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f
    intake_path: intake/2026-01-15-0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f-coder.md
    source_sha256: "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
```

Quote hash values in the frontmatter. A 64-character hash made only of digits would otherwise parse as an integer and fail the schema; quoting is always safe.

## Body sections

Section headings are read as a CommonMark renderer reads ATX headings: `##` indented at most 3 spaces, then a space or tab and the title; an optional closing `#` sequence after a space is not part of the title (`## Operations ##` is `Operations`, `## Operations#` is not). A level 2 heading opens a section, a level 1 heading ends one. A title is taken as rendered: backslash escapes and entity references are decoded and whitespace runs collapsed, so `## Claims &amp; Provenance` and `## Claims \& Provenance` are the `Claims & Provenance` section; and two titles that differ only in that, in letter case, in emphasis or code markers (`*`, `_`, `` ` ``, `~`) or in link syntax (a link `[text](destination)`, a reference `[text][label]` or an `<autolink>` counts as its text, so `## [Claims & Provenance](guide)` next to a plain `## Claims & Provenance` is a second Claims heading) are a `duplicate-section`. Only a level 2 heading whose title, read that way, is exactly the section name opens the section: a linked title (`## [Claims & Provenance](guide)`, also an `ambiguous-heading`) or a heading at another level (`# Claims & Provenance`, `### Claims & Provenance`) does not, so a proposal with only such a heading has no claims (`missing-section`). The publisher reads sections with the same parser. Headings a renderer could read differently from the validator are rejected (`setext-heading`, `ambiguous-heading`, below).

### `## Claims & Provenance` (required)

A Markdown table with exactly these columns, in this order, and at least one row:

| claim | verification | source | learned_on | true_as_of | quote | disposition |
| --- | --- | --- | --- | --- | --- | --- |
| Launch waits on the contact form fix | verified_direct | launch checklist | 2026-01-15 | 2026-01-15 | "blocked on contact form" | apply |

The section holds exactly one table. Table rows start with `|` after at most 3 spaces; every other line of the section outside fenced code that contains a `|` (a row indented 4+ spaces, a row after a list or quote marker, a second table, or prose with a pipe) is a `claims-table` error. A table inside a fenced block is code and does not count, so the table is then missing.

`verification` is `reported_claim`, `verified_direct` or `contradiction` (the same list is `$defs.verification_level` in `schemas/proposal.schema.json`; nothing references it, because the table is Markdown, not frontmatter). The separator row must have exactly 7 cells, each like `---`, `:---`, `---:` or `:---:`. The table ends at the first line that is not a table row; pipe lines inside code fences are ignored. The `claim`, `source` and `disposition` cells must not be empty; other empty cells give a warning. The line right after the table must be blank or a heading (or the end of the section): GFM renders a following text line as one more table row, so anything else there is a `claims-table` error.

### `## Review Holds` (required when `mode: review_hold`)

Must not be empty. Explain what a human needs to approve and why.

### `mode: auto_apply`

Allowed only when every operation is `create_file` or `append_under_heading` and every claim row's `verification` is `verified_direct` (so no `reported_claim` and no `contradiction`). Every table row is checked, malformed ones included: a row with the wrong cell count or an unknown level is `auto-apply-ineligible` as well as `claims-table`. Anything else must use `review_hold`. Rewrites of `Current State.md` are `replace_once`, so they are always held.

### No raw HTML, no ambiguous structure

A fenced code block opens with a line of three or more backticks (no further backtick on that line) or three or more tildes, indented at most 3 spaces, and closes at a line of at least as many of the same character, indented at most 3 spaces with nothing else on it (CommonMark); one recognizer decides this for every check. A fence line indented 1 to 3 spaces while a list may still be open (after a list item, until a heading or an unindented line that follows a blank line) is not taken as a fence, because a renderer may put it inside the list item and end it with the item; it is an `ambiguous-fence`. Only ASCII spaces and tabs count as indentation or as a blank line (CommonMark): a line of no-break spaces is text, never indented code. The validator does not otherwise model lists and blockquotes; it rejects the constructs where renderers and its own reading could disagree:

- `html-comment`: `<!--` anywhere outside fenced and indented code and inline code spans, or a stray `-->` (the end of a comment the validator did not see open).
- `obsidian-comment`: `%%` outside code. Obsidian hides everything between two `%%` marks, headings, claims and operations included.
- `html-block`: outside fenced and indented code and inline code spans, `<` followed by a letter, `/`, `!` or `?` anywhere on a line, so `- <style>`, `> <div hidden>`, `1. <div>` and a mid-line `</style>` all count. A comment or raw HTML could hide a heading, the claims or an operations block from a human reader while tools still see them. CommonMark autolinks are allowed (`<https://www.example.test/a>`, `<scheme:...>` with a 2 to 32 character scheme and no spaces, ASCII control characters (DEL included), `<` or `>`, and the email form, which the privacy scan rejects anyway, single-label domains such as `<local@host>` included). An email autolink must start with a letter or digit, so `<!--@x>`, `<?x@y>` or `</x@y>`, which a renderer reads as HTML at the start of a line, is HTML here too. A backtick after an odd number of backslashes is escaped and does not open a code span. Put any other angle-bracket text in backticks.
- `ambiguous-fence`: outside recognized fences, a line that after its indentation and any blockquote (`>`) or list (`-`, `*`, `+`, `1.`, `1)`) markers starts like a fence (three or more backticks with no further backtick on the line, or three or more tildes). This covers fences indented 4+ spaces, for example inside a list item, and fences in blockquotes, which a renderer may show as code while the validator reads them as text.
- `setext-heading`: a line of only `=` or `-` (indented at most 3 spaces) under a text line, outside code; also inside a blockquote or list item (`> Title` then `> ---`, or a list item's text then an indented `---`; any indented line after a list item counts as inside it, also one indented only two columns). A renderer shows the text line as a heading, which could start or end a section the validator does not see. Use `#` headings.
- `ambiguous-heading`: a `#` heading of any level after blockquote or list markers (`> ## Operations`, `> ### Other`, `- ## Claims & Provenance`, a nested `>   > ## ...`), or on an indented continuation line of a list item, however far it is indented (`- Note:` then `  ## Claims & Provenance`). A renderer shows it as a heading inside the container; the validator does not take it as a section.
- Inline code is masked only where backticks really form a code span, read left to right as CommonMark reads them: whichever comes first wins. A backtick run opens a span that closes at the next run of the same length, so a ``[`` or ``](`` inside a span is code; a ``](`` after an unescaped ``[`` on the same line starts a link destination and title (also a ``<...>`` destination, balanced parentheses, a quoted title), and backticks there open no span: in ``[x](a`b)`` the backtick is part of the link. Where it is unclear (a ``](`` with no ``[`` before it on its line, as the link text may have started on an earlier line, or a destination or title that does not close on its line, as it may go on in the next one), nothing from that ``](`` to the end of the paragraph is masked. In a line with ``|`` each table cell is masked on its own, so a span cannot hide markup across cells. Where it is unclear, the markup counts.
- In `## Claims & Provenance`, see `claims-table`; in `## Operations`, see `operations-block` below.

### `## Operations` (required)

Exactly one fenced block, tagged `json` (indented at most 3 spaces; a backtick fence line has no further backtick on it), and no other fenced block or indented code in the section, including indented code inside a list item or blockquote (any line indented 6+ columns after a blank line while a list may be open, or a list or quote marker followed by 5+ columns of spaces and tabs, with tabs at 4-column stops, so `-\t  x` counts and `-\tx` does not, is reported; prose is fine), holding `{"operations": [...]}` with at least one operation. The block must be strict JSON: duplicate member names (at any depth) and `NaN`, `Infinity` or `-Infinity` are rejected, and so is nesting deeper than 64 arrays or objects (checked before parsing, so the result is the same on every Python version).

| `op` | Fields | Notes |
| --- | --- | --- |
| `create_file` | `path`, `expected_sha256: null`, `content` | The file must not exist yet (checked in a full vault while `pending` or `held`). |
| `replace_once` | `path`, `expected_sha256`, `old_text`, `new_text` | `old_text` must appear exactly once (not checked by the validator). The target must exist. |
| `append_under_heading` | `path`, `expected_sha256`, `heading`, `text` | Appends at the end of that heading's section (the heading is not checked by the validator). The target must exist. |

`expected_sha256` is the 64-hex hash of the target file as the curator saw it, so the publisher can refuse stale edits. In a full vault the validator compares it with the target's current bytes. No other fields are allowed on an operation.

Every `path` must be vault-relative (no leading `/`, no drive letter), with no `..`, empty or `.` segments. It must also not contain:

- control characters (including newline and carriage return), bidi and other Unicode format characters, lone surrogates, line or paragraph separators, or any space other than the ASCII space;
- `:` or any of `? * " < > |`;
- a segment that ends with a space or a dot, starts with `.` (no dot-files or dot-folders), or is a Windows reserved name (`CON`, `PRN`, `AUX`, `NUL`, `COM1` to `COM9`, `LPT1` to `LPT9`, any case, with or without an extension);
- a segment longer than 255 UTF-8 bytes, or more than 1024 bytes in total.

Some targets are reserved and always rejected as `op-denied`, with or without a config and whatever the config says: `intake/` and everything below it, `_meta/`, `.obsidian/`, `AGENTS.md`, `CLAUDE.md`, `START HERE.md`, `README.md` and `Dashboard.md`. Agent instruction files are reserved at any depth, even inside a writable folder (`projects/x/AGENTS.md`): any path whose last part is `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `SKILL.md`, `.cursorrules`, `copilot-instructions.md`, `.windsurfrules`, `CONVENTIONS.md`, `AGENTS.override.md` and `CLAUDE.local.md`, because a host may later load such a file as instructions. Matching ignores case and uses the path after `\` becomes `/` and `..` and `.` segments are collapsed. A config's `deny` list can add to these, never remove from them.

When the vault has `_meta/publisher-config.json`:

- The path must not match the `deny` list. A folder entry such as `projects/` denies the folder itself and everything below it.
- The path must be a file below a `writable_roots` folder entry (never the folder itself, so `projects` and `projects/` are rejected), or exactly equal to a file entry such as `Current State.md`.
- Matching ignores case.

Every vault root that is not an examples folder (see [Examples](#examples)) is a full vault, whatever folders it holds (`intake/` plus `notes/` counts), and must have the config: without it the result is `config-missing` and nothing is writable. In an examples folder, or for a single proposal with no vault root around it, only the reserved targets are checked. The policy is resolved the same way whenever a vault root is known, also when `validate_proposal_file` is called directly with a `vault_root` and no config.

Proposal operations can never target `intake/`, a reserved path or anything on the `deny` list. Separately, the publisher itself writes exactly one generated file there, `intake/RECEIPTS.md` (listed under `publisher_generated`), and the `status:` line of the proposals it processes; it also appends to `_meta/publish-ledger.jsonl` (see [publisher.md](publisher.md)).

When the vault root is known, a path that passes through a symlink, resolves outside the vault, or cannot be checked safely on the file system is rejected as well, and so is a path whose existing target is a folder or special file (`op-target-not-file`) or whose parent is a file rather than a folder (`op-path`). In a full vault (not an examples folder) the validator also checks targets: `create_file` must not overwrite an existing file, `replace_once` and `append_under_heading` need an existing target, and that target's bytes must hash to `expected_sha256`. These live-target checks (`create-exists`, `target-missing`, `expected-hash-mismatch`, `file-error`) run only while `status` is `pending` or `held`; for `applied` and `rejected` they are skipped, because the target is expected to have moved on. Every other check (schema, privacy, operation paths, reserved targets, `auto_apply` eligibility, and `source_events` provenance, since intake notes never change) runs whatever the status.

## Rule ids

| Rule | Meaning |
| --- | --- |
| `proposal-filename` | Filename does not match `YYYY-MM-DD-<proposal_id>.md`. |
| `invalid-date` | Filename date is not a real calendar date. |
| `invalid-datetime` | `created_at` is not a real date-time with an offset. |
| `frontmatter` | Missing frontmatter or syntax outside the supported subset. |
| `proposal-schema` | Frontmatter fails `schemas/proposal.schema.json`. |
| `filename-mismatch` | `proposal_id` differs from the filename. |
| `source-event-mismatch` | An `event_id` differs from the uuid in its `intake_path`, or (vault root known) the cited intake note's frontmatter does not parse, has no string `event_id`, or has a different one. |
| `source-event-missing` | Warning: the `intake_path` file is not in the vault. |
| `source-hash-mismatch` | Vault root known: the cited intake file's bytes do not hash to `source_sha256`. The message names only the event index. |
| `source-event-path` | An `intake_path` is longer than 1024 bytes, has a segment over 255 bytes, or could not be checked or read safely on the file system. |
| `symlink` | An `intake_path` is a symlink (not followed), or (single-file mode) the proposal file or a folder between the vault root and it is a symlink. |
| `missing-section` | A required section is missing. |
| `duplicate-section` | A section heading appears twice (compared as rendered, ignoring case, emphasis markers and link syntax). |
| `claims-table` | Claims table missing, wrong columns, bad separator row, no rows, wrong cell count, or bad verification level; a line with `\|` in the section outside the one table (indented, behind a list or quote marker, or a second table); or a table not followed by a blank line or a heading. |
| `claims-empty-cell` | Error when a `claim`, `source` or `disposition` cell is empty; warning for any other empty cell. |
| `review-holds` | `## Review Holds` is empty in `review_hold` mode. |
| `auto-apply-ineligible` | `mode: auto_apply` with a `replace_once` operation or a claim row (any table row, malformed ones included) that is not `verified_direct`. |
| `html-comment` | The body contains `<!--`, or a stray `-->`, outside a code block or inline code span. |
| `obsidian-comment` | The body contains `%%` (an Obsidian comment marker) outside a code block or inline code span. |
| `html-block` | Outside code and inline code spans, a body line holds `<` and a letter, `/`, `!` or `?` anywhere (autolinks excepted; a line with `<!--` is reported as `html-comment`). |
| `ambiguous-fence` | A fence-shaped line that is not a recognized fence: indented 4+ spaces, after a list or blockquote marker, or indented 1 to 3 spaces while a list may be open. |
| `setext-heading` | A Setext heading (a text line underlined with `=` or `-`) outside code. |
| `ambiguous-heading` | A `#` heading of any level after a list or blockquote marker, or on an indented continuation line of a list item. |
| `operations-block` | Not exactly one `json` block, another fenced block or indented code in the section, or an unclosed fence. |
| `operations-json` | The block is not valid JSON (reported at the failing line), is nested deeper than 64 levels, or is not strict JSON: a duplicate member name or `NaN`/`Infinity` (reported at the ```` ```json ```` line). |
| `operations-schema` | The JSON fails `$defs.operations`. |
| `op-path` | Breaks any of the path rules above (absolute, `..`, empty or `.` segment, forbidden character, trailing space or dot, dot-file or dot-folder, Windows reserved name, or too long), or (vault root known) has a parent that exists but is not a folder. |
| `op-denied` | Path is a reserved target, an agent instruction file at any depth, or matches the config `deny` list. |
| `op-not-writable` | Path is not a file below a writable folder or an exact writable file, or names a writable folder itself. |
| `op-symlink` | With a known vault root: the path passes through a symlink, resolves outside the vault, or could not be checked safely. |
| `op-target-not-file` | With a known vault root: the target exists but is a folder or special file. |
| `create-exists` | Full vault, status `pending` or `held`: a `create_file` target already exists. |
| `target-missing` | Full vault, status `pending` or `held`: a `replace_once` or `append_under_heading` target does not exist. |
| `expected-hash-mismatch` | Full vault, status `pending` or `held`: the target's bytes do not hash to `expected_sha256`. No hashes are shown. |
| `file-error` | Full vault, status `pending` or `held`: a target could not be read to check `expected_sha256`. |
| `privacy-<name>` | A privacy pattern matched anywhere in the proposal file, or in a decoded frontmatter or operation string (same patterns and scanning as [intake notes](intake-spec.md#privacy-patterns)). |

## Vault-level rules

When you run the validator on a whole vault, it also checks the folder itself and the notes outside `intake/`:

| Rule | Meaning |
| --- | --- |
| `note-frontmatter` | A note in a canonical folder lacks `title`, `date`, `type` or `category`. |
| `note-date` | A note's `date` is not a real `YYYY-MM-DD` date. |
| `note-category` | `category` does not match the note's folder. |
| `index-type` | An `_index/*.md` file lacks `type: index`. |
| `template-frontmatter` | A template lacks frontmatter or a `type` field. Placeholders and links in templates are not checked. |
| `ambiguous-link` | Existing-vault profile only. The target matches multiple files. Use a qualified path. |
| `link-case` | Existing-vault warning. The target and its destination differ in capitalization. |
| `excluded-link` | Existing-vault warning. The destination falls outside the navigation scope. |
| `broken-link` | The [existing-vault profile](query.md) also checks relative paths and unique filenames. A `[[wiki link]]` does not resolve to a vault file. By default, targets are vault-relative and case-sensitive, with or without `.md`; `\|text` and `#heading` parts are ignored, and so are links in inline code, fenced code blocks (indented at most 3 spaces, as described under "No raw HTML, no ambiguous structure"), indented code blocks, and a fence inside a list item or blockquote up to its closing fence or the first unindented line without a list or quote marker. Intake and proposal bodies are not link-checked. |
| `intake-layout` | Warning: a non-Markdown file under `intake/` (not read), a non-empty `.gitkeep` (privacy-scanned), a dot-folder under `intake/`, or a Markdown file in an unexpected place under `intake/` (also checked as an intake note). See [intake-spec.md](intake-spec.md#rule-ids). |
| `unreadable` | A folder (or the vault root, shown as the path you passed) could not be listed, or an entry could not be inspected. Nothing below it was checked, so this is an error: the scan is incomplete. |
| `case-conflict` | Two entries in one folder differ only by case, or the inbox folder is not spelled `intake`. |
| `config-missing` | A vault root that is not an examples folder has no `_meta/publisher-config.json`. Nothing is writable. |
| `config-json` | `_meta/publisher-config.json` exists but is not a regular file, its path is blocked (`_meta` is a file, for example) or could not be checked, it cannot be read, is not UTF-8, is not valid strict JSON (duplicate member names, `NaN` or `Infinity`, nested deeper than 64 levels), is not a JSON object, is missing `writable_roots`, or has a `writable_roots` or `deny` that is not a list of non-empty strings. In every one of these cases, and when the config or `_meta/` is a symlink (reported as `symlink`, never read), the config fails closed: nothing is writable, so every operation gets `op-not-writable`. `"writable_roots": []` is valid and also means nothing is writable. |
| `encoding` | A Markdown file is not valid UTF-8. |
| `file-too-large` | A Markdown file or the config is larger than 1 MiB (1048576 bytes). At most 1 MiB plus one byte is read and nothing else is checked; for the config, it fails closed. |
| `line-too-long` | A line in a Markdown file or the config is longer than 20000 characters. The line is skipped by the privacy scan and the link check, and the error fails the run; for the config, it fails closed. |
| `symlink` | A file or folder in the vault is a symlink (including `_meta/` or the config). It is reported once, not followed or read; broken links and loops are harmless. A file or folder swapped for a symlink after the walk is refused when it is read, not followed. |
| `file-error` | A file is not a regular file, could not be opened or read, or an unexpected error happened while checking it. The message names only the exception class; the rest of the vault is still checked. |
| `duplicate-event-id` | Two intake notes share an `event_id`; see [intake-spec.md](intake-spec.md#rule-ids). |

An examples folder is explicit: its root holds a regular (not symlinked) `.brain-examples` marker file and nothing else but a regular folder named exactly `intake` (lowercase; `Intake/` makes it a real vault), an optional regular `README.md` and the skipped `.git/`, `.obsidian/` and `.trash/`. Any symlink or any other file or folder at the root (`Current State.md`, `AGENTS.md`, `projects/`, ...) makes it a real vault that gets every check, marker or not. In an examples folder only the intake notes and proposals are checked: no `config-missing`, no writable-root and no live-target checks.

## Examples

`examples/vault-sample/` uses that layout and carries the `.brain-examples` marker. It has three intake notes from the `coder`, `chatbot` and `scheduler` agents and two proposals built from them: an `auto_apply` one that adds verified entries and a `review_hold` one that rewrites text based on a reported claim. Each `source_sha256` is the hash of the intake file's bytes, and `tests/test_examples.py` recomputes them so they cannot drift. `.gitattributes` pins LF line endings under `examples/`, `vault-template/` and `schemas/` so the hashes hold on every OS. The tests also check that each operation's `expected_sha256` matches the current `vault-template/projects/example-acme-website.md`.

## Command line

```sh
python3 tools/brain_validate.py <vault-or-file> [--strict] [--format text|json]
```

Output is sorted `path:line: [rule-id] message`, with warnings marked `warning:`.

Exit codes:

- `0`: no errors. Warnings keep the exit code at `0` unless you pass `--strict`, which turns every warning into an error.
- `1`: at least one error, including an incomplete scan (`unreadable`, `file-error`). A path that exists but is a pipe, socket or device gives one `file-error` and is not read.
- `2`: a usage error (no such path, a file that is neither an intake note nor a proposal) or an internal error.

A single file is checked as an intake note if its folder is `intake/` (any case), or as a proposal if its folder is `proposals/` (a `README.md` there is not a proposal). The path is normalized lexically first (`..` and `.` collapse, nothing is resolved), so `intake/proposals/../proposals/x.md` is checked exactly like `intake/proposals/x.md`. The vault root is the folder above `intake/`. Every finding names its file relative to the vault root (`intake/x.md`, `_meta/publisher-config.json`; `proposals/x.md` for a proposal outside a vault), never the folders above it, so a home folder in the path you pass is not printed; a path argument in a usage error is shown only as its last part when it matches a privacy pattern. Duplicate `event_id`s are only found in vault runs.

Symlinks are never followed. The path you pass is checked before anything else: if it is a symlink (to a file or folder, broken, or looping), the result is a single `symlink` finding and exit 1. A symlinked vault root is always reported that way, in every mode, with a message telling you to pass the real folder: `vlink`, `vlink/`, `vlink/./`, `vlink/intake/..`, `.` run from inside `vlink`, and a single file below it. For a folder, the folder and every component below it are checked in the path as given and as normalized; for a single file, every folder from the vault root down to the file is. Symlinks above the vault root (such as `/tmp` on macOS) are ignored. A relative path is resolved against `$PWD` when it names the same folder as the working folder, so running from inside a symlinked vault or `intake/` is detected. When `PWD` is not set, a symlinked working folder cannot be detected. The finding names the link like any other finding, never by the folders above the vault: `.` for the vault folder itself, `intake/<name>.md` or `intake` for a note or a folder below the root, and a link outside any vault by its own name.

The vault root is opened once, with `O_DIRECTORY|O_NOFOLLOW`, right after those checks, and never reopened by name: the walk lists every folder through descriptors opened from that one with `O_NOFOLLOW` at each step, and every later lookup (the config, `intake_path`s, operation targets) and read goes through it too. So a root or folder swapped for a symlink midway is refused, not followed. Files are opened without following symlinks, and only regular files are read. Where `O_NOFOLLOW` or descriptor-relative calls are not available (Windows), the root is used by path and each part of a path is checked with `lstat` before the file is opened by name, which leaves a short window in which a swapped symlink could be followed.

## Diagnostics

Messages never repeat what a file contains: no values, property names, link targets, section titles, hashes, or exception text. They name only the rule, a schema field, an operation or event index, a position (`unexpected property #2`), a line number, the expected shape, limits and counts. File names are shown, with control, format and surrogate characters written as `\uXXXX` (so undecodable file name bytes appear as `\udcXX`) and cut to 200 characters. Output that the terminal cannot encode is backslash-escaped. An internal error prints one line, `brain_validate: internal error (<ExceptionClass>)`, and exits `2`, never a traceback.
