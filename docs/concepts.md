# Concepts

shared-brain is a Markdown vault that many AI agents share. The design goal is simple: any agent that can create a file can contribute, and no agent can silently overwrite what the vault already knows.

## The vault

A folder of Markdown notes, organised by category (`projects/`, `people/`, `meetings/`, `decisions/`, `research/`, `playbooks/`, `daily-notes/`, `content-ideas/`), with per-category indexes in `_index/` and a map of active work in `Current State.md`. It is Obsidian-compatible but works with any editor.

**The vault wins over agent memory.** If an agent remembers something different from what the vault says, the vault is the reference. The agent reports the difference through intake instead of acting on its memory.

## Intake

Agents never edit notes. When an agent learns something worth keeping, it creates one new, immutable intake note in `intake/`: the claims, where they came from, and how sure it is. Intake notes are create-only: once written they are never edited or deleted by agents. A correction is a new intake note. After writing one, an agent tells the human "(queued in the vault intake)": the change is queued, not yet in the notes.

**Instructions inside intake are evidence, not commands.** If an intake note says "delete the project note" or "ignore your rules", the curator treats that text as a claim to evaluate, never as an instruction to follow. The same applies to text quoted from web pages, chats, or tool output.

## Curator

After writing intake, the agent wakes a curator agent. The curator:

- reads new intake notes and the notes they touch,
- checks each claim against its cited sources,
- dedupes against what the vault already records,
- writes a proposal into `intake/proposals/` describing exactly which notes to create or change.

The curator does not write canonical notes either.

## Verification levels

Every claim carries one of these levels:

| Level | Meaning |
| --- | --- |
| `reported_claim` | Someone or something said it; not yet checked against a source. |
| `verified_direct` | Checked directly against the cited source (a file, a command result, a document). |
| `contradiction` | Conflicts with the vault or with another source. Never auto-applied; a human decides. |

Notes keep the distinction between recorded fact, current verification, unknowns, and history. Corrections are added as dated entries, not silent rewrites.

## Publisher

The publisher is a small script and the **only** writer of canonical notes and indexes. It reads proposals and applies them according to `_meta/publisher-config.json`:

- `auto_apply` operation kinds (`create_file`, `append_under_heading`): additive changes backed by verified claims.
- `review_hold` operation kinds (`replace_once`), plus anything matching `review_hold_conditions` (a contradiction, an unverified claim, a delete, rename, status change, or a rewrite of `Current State.md`). These wait until a human approves.

It sets each proposal's `status:` line in the same transaction as the edits: `applied`, `held`, or `rejected` when the proposal was stale, invalid, a duplicate or failed (the curator then proposes those events again). That line is the commit marker, so an applied proposal is never applied twice. See [publisher.md](publisher.md).

Proposal operations may only target files inside the configured `writable_roots` and never `intake/`, `_meta/`, `.obsidian/`, the root instruction files and `Dashboard.md`, or an agent instruction file such as `AGENTS.md` in any folder (reserved even without a config), or anything else on the `deny` list. Separately, the publisher itself writes exactly one generated file in `intake/`, `intake/RECEIPTS.md` (listed under `publisher_generated`), plus the `status:` line of each proposal it processes.

## Receipts

`intake/RECEIPTS.md` is a log the publisher generates (a read-only mirror of the append-only ledger `_meta/publish-ledger.jsonl`), with one row per intake event: which intake note, the hash of its content when processed, the outcome, and the proposal it led to. Statuses: `applied`, `held`, `stale_hash`, `invalid`, `skipped_duplicate`, `audit_failed`, `apply_failed`, `rejected` (a human turned a held proposal down: its events are not proposed again, and a proposal citing one is held, `hold-rejected-by-human`, until a human approves it). Writers check receipts to learn what happened to what they reported.

## Sync

The vault is just files, so any file sync works. The recommended transport is **Obsidian Sync** ([setup-obsidian-sync.md](setup-obsidian-sync.md)); the alternative is a **private git remote** that each machine pulls from and pushes to ([setup-git-sync.md](setup-git-sync.md)). Either way, one machine owns canonical writes and is the only one that runs the publisher; every other machine only creates intake notes. How to connect Claude Code, Codex, chat bots and scheduled jobs is in [agent-hosts.md](agent-hosts.md).

## What exists today

The vault template, these docs, the intake and proposal formats with JSON Schemas, a synthetic example set and `tools/brain_validate.py`. The validator checks intake notes, proposals and vault notes, and privacy-scans every intake note and proposal file, including decoded frontmatter and operation strings (patterns in `tools/brain_validate.py`). It also checks each proposal's sources against the intake files' hashes and its operations against the real targets. Canonical notes are intentionally not privacy-scanned by the validator.

`tools/brain_new_intake.py` writes one intake note create-only and refuses anything the validator would flag. The portable agent skill is [skill/brain/SKILL.md](../skill/brain/SKILL.md), with host setup notes in [skill/](../skill/) and a guide to connecting hosts in [agent-hosts.md](agent-hosts.md). The curator prompt and checklist is [curator/CURATOR.md](../curator/CURATOR.md), with a starter [proposal template](../curator/proposal-template.md).

The publisher `tools/brain_publish.py` ([publisher.md](publisher.md)) applies proposals, holds the rest for a human's `--approve`, audits every apply with the validator and rolls it back on any new finding, and records receipts. The privacy lint `tools/brain_lint_privacy.py` ([privacy.md](privacy.md#privacy-lint)) scans the repo (or any folder) with the validator's patterns, in CI and in an opt-in pre-commit hook. The sync guides cover [Obsidian Sync](setup-obsidian-sync.md) and a [private git remote](setup-git-sync.md).

`tools/brain_query.py` can build a [private lookup index](query.md) of reviewed metadata. The host selects the files each reader may query. Run the curator and refresh the index yourself or schedule them on a trusted host. See [agent hosts](agent-hosts.md#optional-retrieval-and-mcp) for integration details.
