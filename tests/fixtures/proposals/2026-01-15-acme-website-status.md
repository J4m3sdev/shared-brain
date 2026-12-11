---
schema_version: 1
proposal_id: acme-website-status
created_at: "2026-01-15T10:00:00+00:00"
created_by: curator
mode: auto_apply
status: pending
source_events:
  - event_id: 0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f
    intake_path: intake/2026-01-15-0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f-coder.md
    source_sha256: a0e786eff19b2bff4324c64fb3b908b32cd688183183f777bbe2db8f93d3c634
---

# Proposal: Acme website status

## Claims & Provenance

| claim | verification | source | learned_on | true_as_of | quote | disposition |
| --- | --- | --- | --- | --- | --- | --- |
| Launch waits on the contact form fix | verified_direct | launch checklist | 2026-01-15 | 2026-01-15 | "blocked on contact form" | apply |

## Operations

```json
{"operations": [
  {"op": "append_under_heading", "path": "projects/example-acme-website.md",
   "expected_sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
   "heading": "## Sources and history",
   "text": "- 2026-01-15: Launch waits on the contact form fix (launch checklist)."}
]}
```
