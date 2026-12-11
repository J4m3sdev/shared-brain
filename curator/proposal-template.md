---
# Copy this file to intake/proposals/YYYY-MM-DD-<proposal_id>.md and replace every value.
schema_version: 1
# A slug; it must equal the <proposal_id> part of the filename.
proposal_id: example-acme-website-update
# When you wrote the proposal: date, time with seconds, and an offset.
created_at: "2026-02-04T09:00:00+00:00"
created_by: curator
# review_hold is the safe default; auto_apply has strict rules (see curator/CURATOR.md).
mode: review_hold
# New proposals are always pending.
status: pending
# One item per intake note this proposal is built from. source_sha256 is the SHA-256 of
# that intake file's bytes, quoted so an all-digit hash stays a string; the zeros and the
# uuid below are placeholders.
source_events:
  - event_id: 00000000-0000-4000-8000-000000000001
    intake_path: intake/2026-02-03-00000000-0000-4000-8000-000000000001-coder.md
    source_sha256: "0000000000000000000000000000000000000000000000000000000000000000"
---

# Proposal: example update to the Acme website project

One or two sentences on what this proposal changes and why.

## Claims & Provenance

One row per claim. The verification column is reported_claim, verified_direct or
contradiction; disposition says what happens to the claim (for example apply or hold).

| claim | verification | source | learned_on | true_as_of | quote | disposition |
| --- | --- | --- | --- | --- | --- | --- |
| Launch is set for 2026-02-10 | verified_direct | launch checklist | 2026-02-03 | 2026-02-03 | "launch on 2026-02-10" | apply |
| Sam will announce the launch | reported_claim | Alex in team chat | 2026-02-03 | 2026-02-03 | "Sam announces it" | hold |

## Review Holds

Required because the mode is review_hold. Say what a human must approve: here, that the
announcement owner comes from a reported claim nobody checked directly.

## Operations

Exactly one json block. expected_sha256 is the SHA-256 of the target file's current bytes
(the zeros are a placeholder); create_file uses null instead.

```json
{"operations": [
  {"op": "append_under_heading",
   "path": "projects/example-acme-website.md",
   "expected_sha256": "0000000000000000000000000000000000000000000000000000000000000000",
   "heading": "## Current context",
   "text": "- Launch is set for 2026-02-10. (verified_direct, launch checklist)"}
]}
```
