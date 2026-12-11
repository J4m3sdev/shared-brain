# Publisher

`tools/brain_publish.py` applies curator proposals from `intake/proposals/`. It is the only writer of canonical notes and indexes, of `intake/RECEIPTS.md`, of the ledger `_meta/publish-ledger.jsonl`, and of a proposal's `status:` line. Every rule about what a proposal may contain or target comes from `tools/brain_validate.py` (see [proposal-spec.md](proposal-spec.md)); the publisher adds the decisions, the writing and the receipts.

In short:

- Nothing runs it automatically; you run it (CI runs `--dry-run` on `vault-template`).
- The proposal's `status:` line is the commit marker: it is set to `applied` in the same transaction as the edits, so an applied proposal is never applied twice.
- Every failure (`stale_hash`, `invalid`, `skipped_duplicate`, `audit_failed`, `apply_failed`) sets `status: rejected`, so the curator treats those events as new and proposes them again.
- No operation may target `_index/` (`index-target`, `invalid`): the publisher regenerates the indexes itself.
- `--dry-run` judges each proposal against the vault as it is now and writes nothing.
- `--approve` approves exactly one held proposal, the version a human reviewed (its bytes must still match its hold receipt).
- It needs `O_NOFOLLOW`, directory descriptors and `flock`; on Windows it refuses to run (`unsupported-platform`).

## Command line

```sh
python3 tools/brain_publish.py --vault <vault> [--proposal intake/proposals/<file>.md ...]
                               [--dry-run] [--json]
                               [--approve <proposal_id> --approved-by <slug>]
```

`--approve` needs exactly one `--proposal`: `--proposal <file> --approve <proposal_id> --approved-by <slug>`.

- Proposals are processed one at a time in file name order. `--proposal` (repeatable) limits the run to those files; a path outside `intake/proposals/` or a file that is not there is a usage error.
- `--dry-run` makes every decision and reports it, and writes nothing at all: no notes, no indexes, no status lines, no ledger line, no receipts. Each proposal is judged against the vault as it is (a later proposal is not judged against the writes an earlier one would make), except that duplicates are tracked as in a real run. The post-apply audit needs the writes, so it does not run.
- `--json` prints one JSON document on stdout: `{"ok", "exit_code", "dry_run", "counts", "results", "findings"}`. Each result is `{"path", "status", "proposal_id", "ops", "findings": [{"rule", "op"}]}`, plus `approved_by` when used; `findings` at the top level holds run-level problems (config, lock, ledger, receipts, rollback conflicts). The JSON document is printed on these errors too. Usage errors print only a message on stderr.
- `--approve <proposal_id> --approved-by <slug>` is a human's approval of one `held` proposal: it is applied even though it would otherwise be held. It needs exactly one `--proposal <file>`; that file's `proposal_id` must be the id given, its `status:` must be `held`, and its bytes must hash to the `proposal_sha256` of its latest `held` receipt, so the approval covers exactly the version that was held. Anything else is a usage error (exit `2`), including approving a `pending` proposal. To approve a proposal that changed after its hold, run the publisher without `--approve` first: the changed version is held again with a new receipt, and that version can then be reviewed and approved. Every other check still runs (validation, hashes, duplicates, the audit). Both options are slugs and go together.
- Text output is one line per proposal, `<file>: <status> (<n> op(s)) [rule] op <i> ...`, and a summary on stderr. Messages name only rule ids, proposal files and operation indexes, never file contents, target text or hashes.
- No value goes to the output, the ledger, `intake/RECEIPTS.md` or an index without being scanned first. A proposal file name that matches a privacy pattern (see [privacy.md](privacy.md)) is shown as `(redacted)` and recorded as `null`; a cited `intake_path` that matches one is recorded as `(redacted)`; an index title that matches one is replaced by the file name.

Exit codes: `0` every proposal was applied, held or skipped as a duplicate, or there was nothing to do; `1` at least one was `stale_hash`, `invalid`, `audit_failed` or `apply_failed`; `2` a usage, config, lock, ledger, platform or internal error (`brain_publish: internal error (<ExceptionClass>)`, never a traceback), a rollback that could not undo everything (`rollback-conflict`, `rollback-failed`), a receipt that could not be appended (`ledger-write-failed`), or `intake/RECEIPTS.md` that could not be regenerated (`receipts-failed`); `130` interrupted.

## What is processed

- `status: pending` proposals, and `status: held` ones. A held proposal that is still only waiting for a human gets no new receipt; one that has since become stale, invalid or a duplicate is recorded like any other.
- `applied` and `rejected` proposals are done and skipped. A proposal with no `status:` or an unknown one is `invalid`.
- The `status:` line may come after a UTF-8 byte order mark and may end in a `# comment`; the comment is kept when the value is rewritten.
- A file in `intake/proposals/` that cannot be read or whose frontmatter does not parse is `invalid`. A malformed field (a list where a string belongs, a number for `source_events`) is `invalid` too, never an internal error.
- The same result for the same file is recorded only once: a new receipt is written only when the file's bytes (`proposal_sha256`), the status or the rules changed. A proposal that is resubmitted with changes is recorded again.

## Statuses

| Status | When | What is written |
| --- | --- | --- |
| `applied` | Valid, current, eligible (or approved), applied and audited. | The targets, the touched indexes, `status: applied`. |
| `held` | Valid and current, but the approval rules need a human, or it is already `held` and not approved (`awaiting-approval`). | `status: held` only. |
| `stale_hash` | A source or target changed since the curator hashed it: `source-hash-mismatch`, `expected-hash-mismatch`, `create-exists` (the `create_file` target exists), `target-missing`, `target-changed`. | `status: rejected` only. |
| `invalid` | Any other validator finding (errors and warnings alike), a publisher-owned target (`index-target`), a target whose folder differs only in case from a category folder or another target (`path-case`), appended text that is not inert (`append-text`), new file content that matches a privacy pattern (`privacy-<name>`), an unreadable or unparsable file, a missing or unknown status, or a `status:` line that cannot be set to `applied` (`status-line`). | `status: rejected` when the line can be edited. |
| `skipped_duplicate` | The `proposal_id` is already `applied` in the ledger (`proposal-applied`), or every source event was already applied by another proposal (`events-applied`). | `status: rejected` only. |
| `audit_failed` | The applied vault got a new validator finding; everything was rolled back. | `status: rejected` only. |
| `apply_failed` | `old_text` is not there exactly once (`old-text-count`), the heading is not there exactly once (`heading-count`), the target's frontmatter does not parse (`frontmatter`), it has a Setext heading (`setext-heading`) or an unclosed fence (`target-markup`), a target is not UTF-8 (`encoding`), not a regular file (`target-not-file`), a symlink (`symlink`), hard-linked (`hard-link`), too large (`file-too-large`), unreadable (`file-error`), a category folder could not be listed for its index (`index-unreadable`), a folder was moved (`target-moved`), a staged file changed before it was in place (`staging-changed`), or a write failed (`write-failed`). Everything was rolled back. | `status: rejected` only. |

`rejected` tells the curator the proposal is finished and its events count as new (see `curator/CURATOR.md`). If marking the status fails, the receipt says `status-not-updated`.

The order of checks for one proposal: duplicates, then the validator (with the vault's config and pinned root), then the publisher's own target rules (no operation may target `_index/`, which the publisher regenerates; no case variants: `path-case`), then every `source_sha256` against the intake file's bytes, then the plan (each target's `expected_sha256` against its bytes now; a `create_file` target must not exist; each edit computed in memory), then the approval decision, then the transaction, which repeats the checks under the lock (see below).

## Approval

A proposal is applied without a human only when all of these hold; otherwise it is `held`, with the reasons as rules:

- `mode: auto_apply` (`hold-mode`). The validator already makes an `auto_apply` proposal with a `replace_once` or a claim that is not `verified_direct` `invalid`.
- Every operation kind is allowed by the config: listed in `approval.auto_apply` (or not listed anywhere while `approval.default` is `auto_apply`) and not in `approval.review_hold` (`hold-op`).
- For each of `approval.review_hold_conditions`: `contradiction` (a claim row is `contradiction`, `hold-contradiction`), `unverified_claim` (a row is not `verified_direct`, `hold-unverified-claim`), `current_state_rewrite` (any operation on `Current State.md`, `hold-current-state`), `status_change` (any operation whose `old_text`, `new_text`, appended `text` or created `content` has a `status:` line, also after a list or quote marker, `hold-status-change`). `delete` and `rename` cannot occur: there are no such operations.
- Every claim row has the level `approval.auto_apply_requires_verification` (`hold-verification`).

## Operations

- `create_file` writes `content` exactly as given. Missing folders below the target's writable root are created (and removed again on rollback).
- `replace_once` replaces `old_text`, which must occur exactly once in the target, with `new_text`.
- `append_under_heading` needs an ATX heading (`#` to `######`) that occurs exactly once in the target's body, outside code fences. Headings are compared as a CommonMark renderer reads them: level and title, with up to three leading spaces and an optional closing `#` sequence ignored. A heading-like line in the frontmatter never matches. A target whose body has a Setext heading (`setext-heading`) or an unclosed fence (`target-markup`) is refused, because its sections are not certain. The text is added after the last non-blank line of that heading's section (which ends at the next heading of the same or a higher level), with a blank line kept before the next heading.
- Appended text must be inert (`append-text`, `invalid`): no line that could close frontmatter (`---`, `+++`), start or underline a heading, open a fence, and no HTML, HTML comment or `%%` comment; the target's body after the append must get no new hidden-markup or heading finding from the validator.
- Several operations on one file apply in order; each `expected_sha256` is the hash of the file before the proposal.

## Writing

The vault root is pinned once: the path is normalized (a trailing `/` or `/.` is removed, and `..` after a folder name is refused as a usage error), its parent is opened, and the last component is opened from it with `O_DIRECTORY|O_NOFOLLOW`; the result must be the same folder (`st_dev`, `st_ino`) that was checked before. Every read and write goes through descriptors opened from the root with `O_NOFOLLOW`, so a symlinked folder on the way is refused, not followed. The folder descriptors stay open for the whole proposal, and right before and after each write the folder is checked to still be the one reached from the root (`target-moved`).

Each file is written to `.tmp-publish-<random>` in its own folder (`O_CREAT|O_EXCL|O_NOFOLLOW`, mode 0600), given its permission bits, synced, and moved into place: `link()` for a new file, which never replaces anything, and `rename()` for an existing one, keeping its permission bits. Right before that, the target is read again through the folder descriptor and must still hold the bytes the plan was made from (`target-changed`). Right after it, the name must be the staged file (`st_dev`, `st_ino`) with exactly the staged bytes, read through the still open descriptor (`staging-changed`); then the folder is synced. The temporary name is removed only while it is still the staged file. A file the publisher reads or rewrites (a target, the ledger, `intake/RECEIPTS.md`, a proposal) must be a regular file with exactly one link; a hard-linked file is refused (`hard-link`, `ledger-invalid`), so a write never changes a file outside the vault.

An exclusive `flock` on `_meta/` is held for the whole run, dry runs included: contention for 10 seconds gives `busy` (the environment variable `BRAIN_PUBLISH_LOCK_TIMEOUT`, a finite number of seconds of 0 or more, changes the wait and exists for tests), any other lock error gives `lock-failed`, and both refuse the run (exit `2`). The publisher needs `O_NOFOLLOW`, directory descriptors and `flock`; where they are missing (Windows) it refuses to run (`unsupported-platform`).

The lock only works with writers that take it. The publisher assumes that every other tool writing canonical notes, indexes or proposals is a cooperating writer that takes the same lock. A person or program that edits a file without the lock can still race the publisher: the checks above narrow the window to the moment between the last re-read and the `rename()` (and between the post-apply audit and the end of the transaction), and any change they catch makes the proposal fail or leaves the other writer's edit in place, but POSIX has no compare-and-swap for file contents, so an edit made inside that window can be replaced. Edit canonical notes through proposals, or while no publisher runs.

## The transaction and the audit

For each proposal that applies, the publisher:

1. runs the validator in strict mode on the whole vault (through the pinned root) and keeps the findings;
2. reloads `_meta/publisher-config.json` and repeats every check under the lock with that config: validation (including provenance), every `source_sha256`, the plan and the approval decision. A config that no longer loads makes the proposal `invalid`; a proposal that now needs a human is `held`;
3. writes the targets, then regenerates `_index/<category>.md` for every category folder a target is in, and last sets the proposal's `status:` line to `applied`, but only while the proposal still holds the bytes read at the start (a proposal changed during the run is not overwritten). Before each file is written, its original bytes, permission bits and identity are recorded, and before each staged file is linked or renamed into place its identity is recorded, so a failure at any later point can be undone;
4. runs the validator again. Any finding on the proposal itself, a source it cites, a target or a touched index fails the audit, even one that was already there before. Elsewhere, any finding that was not there before, warnings included, fails it. A failed audit rolls everything back and the result is `audit_failed`;
5. checks that every file written is still the file it put there, with the bytes it wrote.

The `status:` line is the commit marker: it is the last write, and a rollback restores it too. Setting `status: applied` in the same transaction is what keeps a correct apply from failing its own audit: the validator checks live targets (`create-exists`, `target-missing`, `expected-hash-mismatch`) only for `pending` and `held` proposals, and those checks describe the vault before the edit. The one kind of new finding the audit accepts is such a live-target finding on another `pending` or `held` proposal: the apply has made it stale, and it gets its own `stale_hash` receipt when the publisher reaches it (a `held` one on any later run). Findings that were already there before on unrelated files (for example an `invalid` proposal still in the folder) do not block later proposals.

An error while writing, or an interrupt, rolls back the same way (`apply_failed`, or exit `130`). A rollback restores every file to its original bytes and permission bits and removes every created file and folder, but only where the file is still what this run wrote: a file someone else changed meanwhile is left alone and reported as `rollback-conflict`; a file that could not be restored for another reason is reported as `rollback-failed`. Every file is tried, the findings name only paths and rule ids, and the run stops (exit `2`): check those files before running again. A crash between the writes and the ledger line can leave an applied proposal without a receipt; its `status: applied` line is the commit marker, so it is not applied twice.

## Indexes

`_index/<category>.md` is regenerated from the files (a category folder that cannot be fully listed fails the proposal with `index-unreadable` instead of giving a short index), in the exact format of `vault-template/_index/`: the frontmatter (`title: <Category> index`, `type: index`, `category`, `generated: true`), the heading, the "Generated by the publisher" line, `## All notes`, then one `- [[<path without .md>|<title>]]` line per Markdown file below the category folder, sorted by path. The title is the note's frontmatter `title` (with `[`, `]`, `|` and control characters removed), or the file name. The same files always give byte-identical output.

## Ledger and receipts

`_meta/publish-ledger.jsonl` is append-only JSON Lines: each receipt is one `\n`-terminated line written with `O_APPEND` (short writes are continued until the whole line is written) and synced, and the file is never rewritten. If the append fails, the ledger is truncated back to its previous size where possible, the run stops with `ledger-write-failed` (exit `2`) and does not report success; a proposal applied just before still has its `status: applied` line, so it is not applied twice. A record holds `ts` (UTC), `proposal_id`, `proposal_path`, `proposal_sha256` (the proposal file's bytes after the publisher marked it; for `held` this is what `--approve` checks), `status`, `ops` (the operation count), `rules` (rule ids), `events` (each `event_id`, `intake_path` and `source_sha256` that passes the proposal schema) and `approved_by` when used. It never holds file contents or target text; a `proposal_id` or file name that is not a plain slug, or that matches a privacy pattern, is recorded as `null`. A ledger line that is not a complete valid record of exactly these fields and types refuses the run (`ledger-invalid`, exit `2`), because duplicate detection and approvals depend on it.

After every run that is not a dry run, `intake/RECEIPTS.md` (when the config lists it under `publisher_generated`) is regenerated from the ledger as a read-only mirror: the template's header, then one row per intake event, from the first `applied` record that cites it, else from its latest record, sorted by `intake_path`. The `note` column holds the rule ids, and `approved by <slug>` for an approval. The file stays below 1 MiB, so the validator can still read it: when the rows do not fit, the newest are kept and a line says how many older rows are left out (every record stays in the ledger). If it cannot be written, the run reports `receipts-failed` (exit `2`) after the proposals were processed; the ledger is still complete.

## Config

`_meta/publisher-config.json` must load cleanly with the validator's rules (`config-missing`, `config-json`, `symlink`) and must also have an `approval` object with the lists `auto_apply`, `review_hold` and `review_hold_conditions`, a string `auto_apply_requires_verification` and a `default` of `auto_apply` or `review_hold`, and, if present, a list `publisher_generated` (`config-approval`). Anything else refuses every proposal (exit `2`), and nothing is written.

## Rule ids

Besides every validator rule (reported for `invalid` proposals) and the statuses above:

| Rule | Meaning |
| --- | --- |
| `proposal-applied` | Duplicate: this `proposal_id` is already applied. |
| `events-applied` | Duplicate: every source event was applied by another proposal. |
| `index-target` | An operation targets `_index/`, which only the publisher regenerates. |
| `path-case` | A target's folder differs only in letter case from a category folder, or two targets are spellings of one path. |
| `append-text` | Appended text is not inert (frontmatter or heading lines, fences, HTML, comments, `%%`), or would give the target a new hidden-markup finding. |
| `privacy-<name>` | New file content matches a privacy pattern the file did not match before (raw text or decoded frontmatter values). |
| `awaiting-approval` | Held: the proposal is already `held` and was not approved with `--approve`. |
| `source-hash-mismatch` | A cited intake file's bytes do not hash to `source_sha256` (or it cannot be read). |
| `expected-hash-mismatch` | A target's bytes do not hash to `expected_sha256`. |
| `create-exists` | A `create_file` target already exists. |
| `target-missing` | A `replace_once` or `append_under_heading` target does not exist. |
| `target-changed` | A target changed between the plan and the write. |
| `target-moved` | A folder on the way to a target was moved or replaced during the write. |
| `staging-changed` | The staged file was replaced or changed before or while it was moved into place. |
| `hard-link` | A target has more than one hard link. |
| `setext-heading` | The `append_under_heading` target has a Setext heading, so its sections are not certain. |
| `target-markup` | The `append_under_heading` target has an unclosed fence. |
| `index-unreadable` | A category folder could not be fully listed to regenerate its index. |
| `target-not-file` | A target is not a regular file. |
| `symlink` | A target or folder on the way is a symlink, or the vault folder is. |
| `file-error` | A target or the proposal could not be read. |
| `file-too-large` | A target or the proposal is larger than 1 MiB. |
| `encoding` | A target or the proposal is not UTF-8. |
| `frontmatter` | The proposal's frontmatter does not parse, or an `append_under_heading` target's does not. |
| `old-text-count` | `old_text` is not in the target exactly once. |
| `heading-count` | The heading is not a Markdown heading, or is not in the target exactly once. |
| `write-failed` | Writing failed; everything was rolled back. |
| `status-line` | The proposal's `status:` line is not a plain one-line value, so it cannot be set to `applied`. |
| `status-not-updated` | The `held` or `rejected` status could not be written (the receipt is still recorded). |
| `hold-mode` | Held: `mode: review_hold`. |
| `hold-op` | Held: the operation kind needs review under `approval`. |
| `hold-contradiction` | Held: a claim is a `contradiction`. |
| `hold-unverified-claim` | Held: a claim is not `verified_direct`. |
| `hold-verification` | Held: a claim does not have `approval.auto_apply_requires_verification`. |
| `hold-current-state` | Held: an operation touches `Current State.md`. |
| `hold-status-change` | Held: an operation's text has a `status:` line. |
| `config-missing` | No `_meta/publisher-config.json`; nothing is published. |
| `config-approval` | `approval` or `publisher_generated` is missing or malformed; nothing is published. |
| `busy` | Another publisher held the lock for the whole wait. |
| `lock-failed` | `_meta/` could not be opened or locked; nothing is published. |
| `ledger-invalid` | The ledger is not a regular file, has more than one hard link, is too large (64 MiB), or has a line that is not a complete valid record. |
| `ledger-write-failed` | A receipt could not be appended to the ledger; the run stopped. |
| `receipts-failed` | `intake/RECEIPTS.md` could not be regenerated. |
| `unreadable` | `intake/proposals/` could not be listed. |
| `unsupported-platform` | No `O_NOFOLLOW`, directory descriptors or `flock`. |
| `rollback-conflict` | A rollback left a file alone because someone else changed it meanwhile; the run stopped. |
| `rollback-failed` | A rollback could not restore a file; the run stopped. |
