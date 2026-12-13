# Sync with Obsidian Sync (recommended)

This guide keeps one shared-brain vault in step across several machines with Obsidian Sync: the machine you work on, and the machines your agents run on. It is the recommended way to sync. The alternative, a private git remote, is in [setup-git-sync.md](setup-git-sync.md). How to point each kind of agent at the vault is in [agent-hosts.md](agent-hosts.md).

Obsidian Sync is a paid service from the makers of Obsidian. shared-brain does not include or depend on any part of it beyond "the files in this folder appear on the other machines". Plans, limits and client options change over time, so check Obsidian's own documentation for the details; this guide only relies on that basic behavior.

## What you need

- An Obsidian account with an active Obsidian Sync subscription, and one remote vault for shared-brain.
- On every machine that holds a copy of the vault, a sync client connected to that remote vault. On a desktop that is the Obsidian app with the remote vault connected in its Sync settings. On a headless agent machine (a server or a container with no screen), use whatever headless or command-line sync option Obsidian offers at the time you set it up, or run the desktop app on that machine. If neither is possible on one of your machines, use one sync method for the whole vault instead, [git](setup-git-sync.md) on every machine: two sync methods have no way to exchange changes with each other.
- Python 3.10+ and a checkout of this repo on every machine that runs a tool (`brain_new_intake.py` on agent machines, `brain_publish.py` and the validator on the publisher machine).

## Roles: one publisher, many create-only writers

Pick **one machine that owns canonical writes**: the publisher machine. Only that machine runs `tools/brain_publish.py`, and it is also the best place to run the curator. Every other machine is create-only.

| Machine | Runs | Writes |
| --- | --- | --- |
| Publisher machine (one) | the curator, `tools/brain_publish.py`, `tools/brain_validate.py` | proposals in `intake/proposals/`, canonical notes, `_index/`, `_meta/publish-ledger.jsonl`, `_meta/publish-holds.jsonl`, `intake/RECEIPTS.md`, proposal `status:` lines |
| Agent machines | agents, `tools/brain_new_intake.py` | new files in `intake/` only |
| Your other devices | Obsidian, for reading | nothing, or new intake notes; approve held proposals on the publisher machine |

Why only one publisher: the publisher's lock (`flock` on `_meta/`) only works between processes on the same machine; it does not travel through sync. Two publishers on two machines could both apply a proposal, both append to the ledger, and leave Sync with two versions of the same file. With one publisher, the files it writes are never written anywhere else, so they never conflict.

Agents on synced machines only ever create new files in `intake/`, through `tools/brain_new_intake.py` (see [intake-spec.md](intake-spec.md#creating-a-note-with-brain_new_intakepy)). Every intake file name holds a fresh uuid, so two machines never create the same name, and nothing an agent writes can conflict with anything else.

## Set it up

1. On the publisher machine, copy the template and check it:

   ```sh
   cp -R path/to/shared-brain/vault-template ~/my-brain
   python3 path/to/shared-brain/tools/brain_validate.py ~/my-brain --strict
   ```

2. Open `~/my-brain` in Obsidian and connect it to a new remote vault in the Sync settings. If Sync offers end-to-end encryption with your own password, use it: intake notes can hold work context.
3. In the Sync settings, check which file types and folders are synced, on every device. The vault needs more than Markdown: `_meta/publisher-config.json`, `_meta/publish-ledger.jsonl` and `_meta/publish-holds.jsonl` are not `.md` files. The config must reach every machine: without it the validator reports `config-missing` (and every operation as not writable), so an agent machine's copy fails `--strict`. The ledger is only read on the publisher machine, but a copy elsewhere is a useful backup. If your settings leave out other file types, turn them on.
4. On each agent machine, connect a sync client to the same remote vault, into a local folder such as `~/my-brain`, and wait until the first sync has finished. Then validate that copy, so you know the agent sees a complete vault.
5. Point the agents at the vault ([agent-hosts.md](agent-hosts.md)) and schedule the curator and the publisher on the publisher machine.

## What to keep out of sync

- `.obsidian/workspace*` and similar per-device layout files. Obsidian Sync has its own settings for which parts of the configuration folder sync; per-device layout is best left local. The validator skips `.obsidian/` at the vault root.
- Temporary files: `intake/.tmp-*` (the intake writer's staging file) and `.tmp-publish-*` (the publisher's, in any folder). They exist only for a moment, and the tools never read them from another machine. If your client syncs hidden files, exclude them. A leftover one in `intake/` is reported by the validator (`intake-layout`); a leftover `.tmp-publish-*` elsewhere (after a publisher run was killed) is not, so look for them after a crash and delete them while no publisher run is active.
- The privacy deny-list `.brain-privacy-deny.local`. It belongs at the root of your shared-brain checkout, never in the vault, and never in any sync.
- Lock files: there are none to exclude. Both tools lock with `flock` on a folder, which creates no file.

## Ordering and timing

Sync is not instant, and there is no order between machines. So:

- An agent's intake note reaches the publisher machine some time after it is written. The curator works on whatever has arrived; the rest is picked up on its next run.
- Run the curator and the publisher on the publisher machine only after the client there has finished syncing. A proposal cites each intake note by its hash (`source_sha256`), so a note that arrives half-written is reported (`source-hash-mismatch`, `stale_hash`) instead of being used.
- Receipts reach the agent machines after the next sync. Agents read `intake/RECEIPTS.md` to see what happened to their notes; until then, their change is "queued in the vault intake".

## Conflicts

With one publisher and create-only agents, Sync has nothing to merge. A conflict means someone edited a file on a machine that should not write it. Depending on the Obsidian version and its settings, Sync either merges concurrent edits to a Markdown file or keeps both versions, one of them as a separate conflict file next to the original. Either way:

- **The publisher machine's version wins** for everything it owns (canonical notes, `_index/`, `_meta/`, `intake/RECEIPTS.md`, proposals). Restore that version from Sync's version history if another one won, and delete any conflict copy.
- **Run the validator** on the publisher machine after any conflict: `python3 path/to/shared-brain/tools/brain_validate.py ~/my-brain --strict`. A conflict copy in `intake/` breaks the file-name rule (`intake-filename`), one in `intake/proposals/` breaks the proposal file-name rule (`proposal-filename`), and a merged ledger that is no longer valid JSON Lines stops the publisher (`ledger-invalid`) before it writes anything.
- **A conflict copy of a canonical note is not flagged**: it looks like one more note, and the next index regeneration lists it. Look for it in the folder (Sync's conflict files have a recognizable name) and delete it.
- A changed proposal is never applied by mistake: an approval covers the exact bytes that were held, and a held proposal that is changed instead of approved (its status set back to `pending`, say) is held again (`hold-after-hold`), even when it would otherwise be applied.

## Backup and recovery

Sync is not a backup on its own: a deletion or a bad edit syncs too.

- **Version history.** Obsidian Sync keeps earlier versions of files for a while (how long depends on the plan). Use it to undo a single bad file.
- **Snapshots.** On the publisher machine, archive the whole vault regularly, for example from a daily scheduled job, and keep a few:

  ```sh
  mkdir -p ~/brain-backups
  tar -czf ~/brain-backups/my-brain-$(date +%Y-%m-%d).tar.gz \
      --exclude='.obsidian/workspace*' -C ~ my-brain
  ```

  Take the snapshot while the publisher is not running, so the notes, the ledger and the proposals in it belong together.
- **Restoring.** Stop the agents' scheduled jobs and the publisher. Restore the whole vault from one snapshot, not single files: the ledger `_meta/publish-ledger.jsonl` is the record of what was applied, and it must match the notes and the proposal `status:` lines next to it. `intake/RECEIPTS.md` is regenerated from the ledger on the next publisher run that is not a dry run. Then check, and only then let Sync spread the restored state and restart the jobs:

  ```sh
  python3 path/to/shared-brain/tools/brain_validate.py ~/my-brain --strict
  python3 path/to/shared-brain/tools/brain_publish.py --vault ~/my-brain --dry-run
  ```

  Intake notes created after the snapshot can be copied back in from the agent machines: names never collide, and the curator treats them as new.
- **Never hand-edit the ledger** or the hold memory `_meta/publish-holds.jsonl`. A line that is not a complete valid record makes the publisher refuse every run (`ledger-invalid`, `holds-invalid`). Restore a known-good copy of both instead. Deleting a `held` line does not lift a hold: the other file still has it.
