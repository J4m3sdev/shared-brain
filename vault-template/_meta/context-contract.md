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
- No secrets, network identifiers, or personal data (see the privacy rules in the shared-brain docs).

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
| receipt status | `applied`, `held`, `stale_hash`, `invalid`, `skipped_duplicate`, `audit_failed`, `apply_failed` |

## Publisher config

`_meta/publisher-config.json` controls what the publisher may do. JSON has no comments, so the fields are described here:

- `writable_roots`: folders (ending in `/`) and single files the publisher may write. Everything else is off limits.
- `deny`: paths the publisher must never write, even if a writable root would allow it: the intake inbox, this `_meta/` folder, Obsidian settings, and the root instruction files.
- `approval.auto_apply`: operation kinds applied without a human, when the change is additive.
- `approval.review_hold`: operation kinds that always wait for human approval.
- `approval.auto_apply_requires_verification`: the minimum claim level for automatic application; anything weaker is held.
- `approval.default`: what happens to an operation kind not listed above.
