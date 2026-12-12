# shared-brain vault

This folder is a shared memory for people and AI agents. Copy it, open it in Obsidian (or any Markdown editor), and sync it between machines: with Obsidian Sync (recommended, `docs/setup-obsidian-sync.md` in the shared-brain repo) or a private git remote (`docs/setup-git-sync.md`). Only one machine runs the publisher; the others only create intake notes.

- Start with [[START HERE]].
- Agents follow [[AGENTS]].
- Active work lives in [[Current State]].

## How changes happen

Agents never edit notes. They create intake notes in `intake/` (format in `intake/README.md`). The curator agent writes proposals in `intake/proposals/`, and the publisher applies them to the notes. Proposal operations can never target `intake/`, the other reserved paths (`_meta/`, `.obsidian/`, the root instruction files, `README.md`, `Dashboard.md`) or anything on the `deny` list. Separately, the publisher itself writes exactly one generated file there, `intake/RECEIPTS.md` (listed under `publisher_generated`).

## Status

The validator, the intake note generator (`tools/brain_new_intake.py` in the shared-brain repo), the agent skill (`skill/brain/SKILL.md`), the curator prompt (`curator/CURATOR.md`) and the publisher (`tools/brain_publish.py`) exist. Nothing runs them automatically: until a curator is run, intake notes simply accumulate in `intake/`, and proposals in `intake/proposals/` wait until someone runs the publisher. A held proposal waits for a human to approve it with the publisher's `--approve` option.
