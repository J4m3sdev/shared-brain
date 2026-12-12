<a href="https://github.com/J4m3sdev/shared-brain">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/card-shared-brain-dark.svg">
    <img alt="shared-brain: Obsidian-first shared memory for AI agents. Claude, Codex, Gemini, Grok, Cursor and any CLI feed one Obsidian vault." src="docs/assets/card-shared-brain-light.svg" width="100%">
  </picture>
</a>

# shared-brain

**Files, not a database. A review queue, not last-write-wins. Works with any agent that can create a file.**

`shared-brain` is a file-based shared memory for many AI agents (coding agents, chat bots, scheduled jobs) that read from and write to one Markdown vault, wherever they run. The vault is plain Markdown and Obsidian-compatible. Agents never edit notes directly: they drop immutable, sourced *intake* notes, a curator agent checks those claims against their sources and proposes changes, and one small publisher script is the only thing that writes canonical notes. Every outcome is logged as a receipt, and anything risky waits for a human.

```mermaid
flowchart LR
  subgraph Agents["Writers (any host)"]
    A1[Coding agent]
    A2[Chat bot agents]
    A3[Scheduled jobs]
  end
  A1 & A2 & A3 -->|"1. create-only intake note"| IN[(intake/)]
  A1 & A2 & A3 -->|"2. wake"| CUR{{Curator agent}}
  IN --> CUR
  CUR -->|"3. verify, dedupe, propose"| PR[(intake/proposals/)]
  PR --> PUB[Publisher script - sole canonical writer]
  PUB -->|"auto_apply: additive and verified"| V[(Vault notes and indexes)]
  PUB -->|"review_hold: needs a human"| H[Human approves]
  H --> PUB
  PUB --> RC[intake/RECEIPTS.md]
  V <-->|"4. sync: Obsidian Sync or git"| S[Other machines and agents]
```

## How it works

1. **Read first.** Agents start from `Current State.md` and `AGENTS.md` in the vault. The vault wins over an agent's own memory.
2. **Write intake, not notes.** When an agent learns something worth keeping, it creates one new file in `intake/` with its claims and sources. It never edits an existing file.
3. **Curate.** The agent wakes a curator agent, which verifies claims against the cited sources, dedupes against what the vault already says, and writes a proposal into `intake/proposals/`.
4. **Publish.** The publisher script applies proposals. Additive, verified changes are applied automatically (`auto_apply`); anything that rewrites, removes, or contradicts existing notes waits for a human (`review_hold`).
5. **Receipts.** Every intake note ends with a row in `intake/RECEIPTS.md`, so writers can see what happened to what they reported.
6. **Sync.** The vault travels between machines with Obsidian Sync (recommended, see [docs/setup-obsidian-sync.md](docs/setup-obsidian-sync.md)) or a private git remote ([docs/setup-git-sync.md](docs/setup-git-sync.md)). One machine runs the publisher; every other machine only creates intake notes. [docs/agent-hosts.md](docs/agent-hosts.md) shows how to connect Claude Code, Codex, chat bots and scheduled jobs.

See [docs/concepts.md](docs/concepts.md) for the full model and [docs/privacy.md](docs/privacy.md) for what must never be written to the vault.

## Repo layout

```
README.md            this file
AGENTS.md            instructions for agents working on this repo
docs/                concepts, specs, publisher, privacy, sync and agent host guides
vault-template/      the starter vault you copy
  AGENTS.md          the vault working agreement for agents
  CLAUDE.md          imports the agreement for Claude-based agents
  START HERE.md      orientation for humans and agents
  Current State.md   map of active work
  Dashboard.md       example Dataview views
  _meta/             context contract and publisher config
  _index/            per-category indexes
  templates/         note templates
  intake/            create-only inbox, proposals, receipts
  projects/ people/ meetings/ decisions/ research/
  playbooks/ daily-notes/ content-ideas/
schemas/             JSON Schemas for intake and proposal frontmatter
tools/               stdlib-only Python tools
  brain_validate.py    the validator
  brain_new_intake.py  writes one valid intake note, create-only
  brain_publish.py     applies proposals: the only writer of canonical notes
  brain_query.py       indexes approved metadata for local lookup
  brain_lint_privacy.py  repo-wide privacy lint
  pre-commit-hook.sh   opt-in git pre-commit hook that runs the privacy lint
skill/               the portable `brain` skill (SKILL.md) and per-host setup notes
curator/             curator prompt and checklist (CURATOR.md), starter proposal
examples/
  vault-sample/       synthetic intake notes and proposals (auto_apply and review_hold)
tests/               unittest suite and fixtures
```

## Quickstart

```sh
python3 tools/brain_validate.py vault-template   # check the template itself
cp -R vault-template ~/my-brain                  # or any folder you open in Obsidian
python3 tools/brain_validate.py ~/my-brain --strict
```

Requires Python 3.10+ and nothing else. Add `--format json` for machine-readable output. Exit code 0 means no errors (warnings keep it 0 unless you pass `--strict`), 1 means errors were found (including a folder or file that could not be read), and 2 means a usage or internal error. The formats are specified in [docs/intake-spec.md](docs/intake-spec.md) and [docs/proposal-spec.md](docs/proposal-spec.md). Run the tests with `python3 -m unittest discover -s tests`. Bare `python3 -m unittest` discovers no tests in this layout. To see the intake flow end to end, read `examples/vault-sample/` and validate it with `python3 tools/brain_validate.py examples/vault-sample --strict`. Open the copied folder as an Obsidian vault (Dataview is optional, used only by `Dashboard.md`), then point your agents at its `AGENTS.md` and at [skill/brain/SKILL.md](skill/brain/SKILL.md) (setup notes per host in `skill/`).

## Submit a note

An agent (or you) records something by creating one intake note:

```sh
python3 tools/brain_new_intake.py --vault ~/my-brain --agent coder \
    --scope projects/example-acme-website --source "Launch checklist" \
    --body "- Launch is set for 2026-02-10. (verified_direct, launch checklist)"
```

It writes `intake/YYYY-MM-DD-<uuid>-coder.md` only if the note passes every intake check (otherwise exit 1, nothing written), never overwrites, and is safe to retry with the same `--date` and `--event-id`. Add `--dry-run` to preview. Details: [docs/intake-spec.md](docs/intake-spec.md#creating-a-note-with-brain_new_intakepy). The curator follows [curator/CURATOR.md](curator/CURATOR.md) to turn intake notes into proposals.

## Publish proposals

```sh
python3 tools/brain_publish.py --vault ~/my-brain --dry-run   # report, write nothing
python3 tools/brain_publish.py --vault ~/my-brain              # apply what may be applied
python3 tools/brain_publish.py --vault ~/my-brain --proposal intake/proposals/<file>.md \
    --approve <proposal_id> --approved-by alex                # approve one held proposal
python3 tools/brain_publish.py --vault ~/my-brain --reconcile <proposal_id> \
    --approved-by alex                                        # resolve an integrity hold
```

The publisher processes every `pending` or `held` proposal in `intake/proposals/`. It applies the ones the config allows without a human, holds the rest until someone approves each one with `--proposal <file> --approve <proposal_id>` (the approval covers the bytes that were held; a changed proposal must be held again first; a renamed or re-numbered copy of a held proposal, or any proposal sharing its source events or target files, is held too), regenerates the touched `_index/` files, and appends one receipt per proposal to `_meta/publish-ledger.jsonl` (mirrored in `intake/RECEIPTS.md`). Each apply is checked by the validator before and after; any new finding rolls it back. It sets each proposal's `status:` line: `applied`, `held`, or `rejected` for a proposal that was stale, invalid, a duplicate or failed, so the curator proposes those events again. Exit code 0 means everything was applied, held or skipped; 1 means a proposal failed; 2 means a usage, config, lock, ledger or internal error, or a rollback that left a file for a human to check. `--approve` clears only reviewable holds. An integrity hold (`hold-unrecorded-applied`: the ledger and the proposal files disagree about what was applied) is resolved only with `--reconcile`, which binds the orphaned applied record to its proposal file after checking its hash, or with `--supersede` marks it superseded; it publishes nothing. It needs a POSIX system (on Windows it refuses to run). Details: [docs/publisher.md](docs/publisher.md).

## Privacy lint

```sh
python3 tools/brain_lint_privacy.py            # every git-tracked file
python3 tools/brain_lint_privacy.py --staged   # staged changes, for a pre-commit hook
```

It scans the repo with the validator's privacy patterns, plus an optional git-ignored local deny-list of terms that must never be committed (`.brain-privacy-deny.local`), and prints only file, line and rule. CI runs it; the pre-commit hook is opt-in. Details: [docs/privacy.md](docs/privacy.md#privacy-lint).

## What's included

- **The vault template** (`vault-template/`), the intake and proposal formats with JSON Schemas (`schemas/`), and a synthetic example set (`examples/vault-sample/`).
- **The validator** (`tools/brain_validate.py`): checks vaults, intake notes and proposals; privacy-scans every intake note and proposal file, decoded frontmatter and operation strings included (canonical notes are intentionally not scanned); checks proposal sources and targets against their hashes; rejects unsafe and reserved operation paths; never follows symlinks; and treats a missing or broken publisher config as "nothing is writable".
- **The intake writer** (`tools/brain_new_intake.py`): creates one valid intake note, create-only.
- **The publisher** (`tools/brain_publish.py`): the only writer of canonical notes; applies proposals, holds the rest for a human's `--approve`, audits and rolls back, and records receipts.
- **The privacy lint** (`tools/brain_lint_privacy.py`) with an opt-in pre-commit hook.
- **Local lookup** (`tools/brain_query.py`) indexes selected notes by path, title, alias and file name. See [the query guide](docs/query.md) for access controls and evidence dates.
- **The agent skill** (`skill/brain/SKILL.md`) with setup notes for Claude Code, Codex and other hosts, and **the curator prompt and checklist** (`curator/CURATOR.md`) with a starter proposal.
- **Guides** for syncing with Obsidian Sync or a private git remote, and for connecting agent hosts (`docs/`).

**Intentionally not built** — There is no automatic runner for the curator or publisher, no vector search and no MCP server.

## What this is not

- Not a hosted service. It is a folder of Markdown files plus small scripts you run yourself.
- No vector search and no MCP server. Agents read and create files. If you already run an Obsidian MCP server, shared-brain can sit in front of it: the MCP server reads, and writes go through intake.
- Not a real-time multi-writer database. Changes are queued, reviewed, and applied by one writer.
- Not a secret store. Secrets and private infrastructure details never belong in the vault.

## Local retrieval

See [Query an existing vault](docs/query.md) for the optional navigation profile, separate privacy checks and scoped local lookup.

## License

MIT, see [LICENSE](LICENSE).

The copyright holder named in LICENSE is the owner's public GitHub handle, and it appears there and in repository references (such as links to this repo or its commits) on purpose, as attribution.
