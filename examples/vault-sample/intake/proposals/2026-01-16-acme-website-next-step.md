---
schema_version: 1
proposal_id: acme-website-next-step
created_at: "2026-01-16T07:35:00+00:00"
created_by: curator
mode: review_hold
status: pending
source_events:
  - event_id: 7a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d
    intake_path: intake/2026-01-15-7a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d-chatbot.md
    source_sha256: "a42433033e87c4e397786eef089c2e24d48dc2615af44cb09847fa6ed55ae7f9"
---

# Proposal: update the Acme website next step

## Claims & Provenance

| claim | verification | source | learned_on | true_as_of | quote | disposition |
| --- | --- | --- | --- | --- | --- | --- |
| Sam will confirm the form fix on staging by 2026-01-23 | reported_claim | intake/2026-01-15-7a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d-chatbot.md | 2026-01-15 | 2026-01-15 | "Sam will confirm the contact form fix on staging by 2026-01-23" | hold |

## Review Holds

- Rewrites existing text in "Resume here" instead of adding to it.
- The target date is a reported claim from a second-hand source; a human should confirm it with Sam first.

## Operations

```json
{"operations": [
  {"op": "replace_once",
   "path": "projects/example-acme-website.md",
   "expected_sha256": "8e1cd78848aefd0690df46f2f13c6e8ad080a7659c5603790e2138c78e3c39e8",
   "old_text": "Sam confirms the contact form fix on staging, then the launch date is set.",
   "new_text": "Sam confirms the contact form fix on staging by 2026-01-23 (reported, not yet confirmed), then the launch date is set."}
]}
```
