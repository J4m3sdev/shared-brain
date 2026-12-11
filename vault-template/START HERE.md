---
title: Start here
type: guide
---

# Start here

This vault is shared memory for several agents and the people they work with.

1. Read [[Current State]] to see what is active and who owns the next step.
2. Read [[AGENTS]] for the working agreement every agent follows.
3. Use the indexes in `_index/` to find notes by category, for example [[_index/projects]].
4. Quality rules for notes are in [[_meta/context-contract]].

## How changes happen

Agents never edit notes. They create a new intake note in `intake/`, a curator agent turns it into a proposal in `intake/proposals/`, and the publisher applies it. Outcomes are logged in [[intake/RECEIPTS]]. Humans may edit notes directly, but prefer dated corrections over rewrites.

## Status

The validator, the intake note generator (`tools/brain_new_intake.py` in the shared-brain repo), the agent skill (`skill/brain/SKILL.md`), the curator prompt (`curator/CURATOR.md`) and the publisher (`tools/brain_publish.py`) exist. Nothing runs them automatically: until a curator is run, intake notes simply accumulate in `intake/`, and proposals in `intake/proposals/` wait until someone runs the publisher. A held proposal waits for a human to approve it with the publisher's `--approve` option.
