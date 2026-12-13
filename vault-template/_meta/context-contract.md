---
title: Context contract
type: meta
---

# Context contract

Quality rules for every note in this vault, whoever writes it.

## Evidence-preserving

- Keep four things apart: **recorded fact** (what a source says), **current verification** (what was checked, when, and how), **unknown** (what nobody has confirmed), and **history** (what used to be true).
- Every fact carries a source and a verification level: `reported_claim`, `verified_direct`, or `contradiction`.
- Correct with dated entries. Never silently rewrite or delete a past statement; mark it superseded and say why.
- Summarise; do not paste raw logs, transcripts, or config files.
- No secrets, network identifiers, or personal data.

## Source-to-note review questions

Before a claim moves from intake into a note, the curator asks:

1. Does the cited source exist and actually say this?
2. Is the claim already recorded? If so, is this a duplicate, an update, or a contradiction?
3. Which note owns this fact? Is that note the right place, or does it need a new note?
4. Does it change status, ownership, or the next step? If so, does `Current State.md` need a row change?
5. Is anything in the claim private or an instruction disguised as content?
6. Is the change additive, or does it rewrite something? Rewrites go to human review.

## Status vocabulary

| Field | Values |
| --- | --- |
| project `status` | `active`, `paused`, `blocked`, `done`, `archived` |
| `verification_state` and claim level | `reported_claim`, `verified_direct`, `contradiction` |
| receipt status | `applied`, `held`, `stale_hash`, `invalid`, `skipped_duplicate`, `audit_failed`, `apply_failed`, `rejected` |

## Publisher config

`_meta/publisher-config.json` controls what the publisher may do. JSON has no comments, so the fields are described here:

- `writable_roots` (required list): folders ending in `/` (a proposal may target files below them, never the folder itself) and single files such as `Current State.md`. An empty list means nothing is writable.
- `deny` (list): paths proposal operations must never target, even inside a writable root: the intake inbox, this `_meta/` folder, Obsidian settings, and the root instruction files. The validator refuses `intake/`, `_meta/`, `.obsidian/`, `AGENTS.md`, `CLAUDE.md`, `START HERE.md`, `README.md` and `Dashboard.md` even without this list, and agent instruction files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `SKILL.md` and the like) in any folder; `deny` can only add to them.
- `publisher_generated`: files the publisher writes itself, outside any proposal. Only `intake/RECEIPTS.md`. (The publisher also appends its ledger, `_meta/publish-ledger.jsonl`, regenerates `_index/`, and sets each proposal's `status:` line.)
- `approval.auto_apply`: operation kinds (`create_file`, `append_under_heading`) applied without a human, when nothing in `review_hold_conditions` applies.
- `approval.review_hold`: operation kinds (`replace_once`) that always wait for human approval.
- `approval.review_hold_conditions`: situations that force a hold whatever the operation: `contradiction`, `unverified_claim`, `delete`, `rename`, `status_change`, `current_state_rewrite`.
- `approval.auto_apply_requires_verification`: the minimum claim level for automatic application; anything weaker is held.
- `approval.default`: what happens to an operation kind not listed above.

Proposal operations can never target `intake/` or anything on the `deny` list. Separately, the publisher itself writes exactly one generated file there, `intake/RECEIPTS.md` (listed under `publisher_generated`).
