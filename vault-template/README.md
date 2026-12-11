# shared-brain vault

This folder is a shared memory for people and AI agents. Copy it, open it in Obsidian (or any Markdown editor), and sync it between machines.

- Start with [[START HERE]].
- Agents follow [[AGENTS]].
- Active work lives in [[Current State]].

## How changes happen

Agents never edit notes. They create intake notes in `intake/` (format in `intake/README.md`). The curator agent writes proposals in `intake/proposals/`, and the publisher applies them to the notes. Proposal operations can never target `intake/`, the other reserved paths (`_meta/`, `.obsidian/`, the root instruction files, `README.md`, `Dashboard.md`) or anything on the `deny` list. Separately, the publisher itself writes exactly one generated file there, `intake/RECEIPTS.md` (listed under `publisher_generated`).

## Status

The validator, the intake note generator (`tools/brain_new_intake.py` in the shared-brain repo), the agent skill (`skill/brain/SKILL.md`) and the curator prompt (`curator/CURATOR.md`) exist. The publisher does not yet: proposals in `intake/proposals/` wait for a human to apply them (or for the publisher, planned for slice 3), and until a curator is run, intake notes simply accumulate in `intake/`.
