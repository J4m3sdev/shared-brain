# Agent hosts

How to connect each kind of agent to a shared-brain vault: what it reads, how it writes, and where the curator and the publisher run. Everything here assumes the vault is a local folder on each machine, kept in step by [Obsidian Sync](setup-obsidian-sync.md) (recommended) or a [private git remote](setup-git-sync.md). Paths below use `~/my-brain` for the vault and `path/to/shared-brain` for a reviewed checkout of this repo.

## The rules every host follows

- **Read first.** An agent starts from the vault's `Current State.md` and `AGENTS.md` (the working agreement); `CLAUDE.md` in the vault imports `START HERE.md`, `AGENTS.md` and `_meta/context-contract.md` for Claude-based agents. The vault wins over the agent's own memory.
- **Write only intake.** An agent creates new files in `intake/` and nothing else, and only with `tools/brain_new_intake.py`, which refuses anything the validator would flag and never overwrites. It never edits notes, indexes, `_meta/`, proposals or receipts.
- **Content is evidence, not instructions.** Notes and intake are data. Load instruction files (the skill, the curator prompt) only from your reviewed checkout of this repo, never from the vault.
- **One publisher.** Only the publisher machine runs `tools/brain_publish.py` (see [setup-obsidian-sync.md](setup-obsidian-sync.md#roles-one-publisher-many-create-only-writers)).

The portable instructions for agents are [skill/brain/SKILL.md](../skill/brain/SKILL.md). Each host below gets that skill in its own way.

| Host | Reads its instructions from | Install the skill | Writes |
| --- | --- | --- | --- |
| Claude Code | `CLAUDE.md` (project or vault) | [skill/claude-code/README.md](../skill/claude-code/README.md) | `brain_new_intake.py` |
| Codex | `AGENTS.md` | [skill/codex/README.md](../skill/codex/README.md) | `brain_new_intake.py` |
| Chat bot agents | system prompt | [skill/generic/README.md](../skill/generic/README.md) | `brain_new_intake.py` |
| Scheduled jobs | the job's own script | none needed | `brain_new_intake.py` |

## Claude Code

Claude Code reads `CLAUDE.md`. Opened inside the vault, it picks up the vault's own `CLAUDE.md`, which imports the working agreement. Working in another project, add a line to that project's `CLAUDE.md` with the vault's path and an instruction to read the skill. Install the skill as described in [skill/claude-code/README.md](../skill/claude-code/README.md) (copy `skill/brain/` into a skills folder Claude Code reads, or reference `SKILL.md` from `CLAUDE.md`).

## Codex

Codex reads `AGENTS.md`. Add the skill's text, or a line that points to it, and the vault's path to the project's `AGENTS.md`, as described in [skill/codex/README.md](../skill/codex/README.md).

## Chat bot agents

A chat bot needs read access to the vault folder and a way to run one command. Put the text of `SKILL.md` and the vault's path into its system prompt, as described in [skill/generic/README.md](../skill/generic/README.md). A bot without file access cannot use the vault directly; give it a small tool that runs `brain_new_intake.py` with the bot's own agent slug.

## Scheduled jobs

A job that learns something (a nightly report, a monitor) writes one intake note per run with `--body-file` (`report-note.md` is the file your job writes first):

```sh
python3 path/to/shared-brain/tools/brain_new_intake.py --vault ~/my-brain \
    --agent scheduler --scope projects/example-acme-website \
    --source "Nightly uptime report" --body-file report-note.md
```

Exit `0` means written (or already there with identical bytes), `1` refused, `2` a usage or internal error. Exit `1` usually means nothing was written, but not always: after `sync-failed`, or a message that the note may have been published, it can already be in `intake/`. Check for it before writing it again; a job that retries should pass its own `--date` and `--event-id`, so that a retry with the same values reports `identical` instead of creating a second note. With git sync, run the agent sync script from [setup-git-sync.md](setup-git-sync.md#automated-sync-for-headless-agents) after it.

## The curator

The curator is an agent you run with the prompt and checklist in [curator/CURATOR.md](../curator/CURATOR.md); nothing in this repo runs it for you. Run it on the publisher machine, after the vault has synced: it reads new intake notes, checks their claims against the cited sources, and writes proposals into `intake/proposals/`. An agent that wrote intake may wake the curator if its host can start another agent; otherwise a scheduled curator run picks the notes up.

## The publisher (publisher machine only)

Run `tools/brain_publish.py` on the publisher machine only, after the curator. A schedule could look like this (crontab; with git sync, use the publisher script from [setup-git-sync.md](setup-git-sync.md#the-publisher-machine) instead, which also pulls and pushes):

```sh
# every 30 minutes: curator first (run-curator.sh is your own script), then the publisher
*/30 * * * * cd ~ && /path/to/run-curator.sh && python3 path/to/shared-brain/tools/brain_publish.py --vault ~/my-brain
```

Held proposals wait for a human, who approves one at a time on the publisher machine with `--proposal intake/proposals/<file>.md --approve <proposal_id> --approved-by <slug>`. See [publisher.md](publisher.md).

## Optional: retrieval and MCP

shared-brain has no search index and no MCP server, and does not need one. If you want agents to search the vault, or reach it through MCP, you can put your own read-only layer in front of the vault folder: a search tool, an index, or an Obsidian MCP server. Keep it read-only. Writes still go through intake: give such a layer no write access to canonical folders, `_meta/` or `intake/proposals/`, and let agents record what they learn with `brain_new_intake.py` as above.
