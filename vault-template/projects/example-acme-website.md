---
title: Example - Acme website
date: 2026-01-05
updated: 2026-01-15
type: project
category: projects
tags: [example, website]
status: active
verification_state: verified_direct
---

# Example - Acme website

Synthetic example note. Once you add real projects, delete it and remove the links to it
from `Current State.md` and `_index/projects.md` (the validator reports any link left
behind as `broken-link`).

## Purpose and scope

Rebuild the public marketing site for Acme at `www.example.test`. Out of scope: the customer portal.

## Current context

- Site is on staging; launch is waiting on one bug fix. (verified_direct, 2026-01-15, launch checklist)

## Decisions and constraints

- 2026-01-08: Use a static site generator; no server-side code. (reported_claim, Alex in planning meeting)

## Where the work lives

- Repository: `acme/website` on the team code host.
- Launch checklist: `docs/launch.md` in that repository.

## Completed and verified

- 2026-01-12: Page templates done and reviewed. (verified_direct, merged change in `acme/website`)

## Unknowns and dependencies

- Unknown: whether the contact form fix needs a mail provider change.

## Resume here

Sam confirms the contact form fix on staging, then the launch date is set.

## Sources and history

- 2026-01-05: Note created from the kickoff summary by the `coder` agent.
- 2026-01-15: Status refreshed from the launch checklist.

See also [[Current State]] and [[_index/projects]].
