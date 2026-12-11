---
schema_version: 1
proposal_id: acme-launch-hold
created_at: "2026-01-16T08:15:00Z"
created_by: curator
mode: review_hold
status: held
source_events:
  - event_id: 0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f
    intake_path: intake/2026-01-15-0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f-coder.md
    source_sha256: 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08
---

# Proposal: change Acme website next step

## Claims & Provenance

| claim | verification | source | learned_on | true_as_of | quote | disposition |
| --- | --- | --- | --- | --- | --- | --- |
| Sam owns confirming the fix | reported_claim | team chat | 2026-01-15 | 2026-01-15 | "Sam will check staging" | hold |

## Review Holds

- Rewrites the "Resume here" line, so a human must approve.

## Operations

```json
{"operations": [
  {"op": "replace_once", "path": "projects/example-acme-website.md",
   "expected_sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
   "old_text": "Sam confirms the contact form fix on staging",
   "new_text": "Sam confirms the contact form fix on staging by Friday"}
]}
```
