# shared-brain vault

This folder is a shared memory for people and AI agents. Copy it, open it in Obsidian (or any Markdown editor), and sync it between machines.

- Start with [[START HERE]].
- Agents follow [[AGENTS]].
- Active work lives in [[Current State]].

## How changes happen

Agents never edit notes. They create intake notes in `intake/` (format in `intake/README.md`). The curator agent writes proposals in `intake/proposals/`, and the publisher applies them to the notes. Proposal operations can never target `intake/`, the other reserved paths (`_meta/`, `.obsidian/`, the root instruction files, `README.md`, `Dashboard.md`) or anything on the `deny` list. Separately, the publisher itself writes exactly one generated file there, `intake/RECEIPTS.md` (listed under `publisher_generated`).

## Status

In slice 1 only the validator exists. The curator and the publisher are planned, not built: intake notes simply accumulate in `intake/` until a curator is wired up, and nothing applies proposals yet.
