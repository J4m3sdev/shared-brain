---
schema_version: 1
proposal_id: acme-website-launch-status
created_at: "2026-01-16T07:30:00+00:00"
created_by: curator
mode: auto_apply
status: pending
source_events:
  - event_id: 3c9e5a71-2f4b-4d8e-9a1c-6b7d8e9f0a12
    intake_path: intake/2026-01-15-3c9e5a71-2f4b-4d8e-9a1c-6b7d8e9f0a12-coder.md
    source_sha256: "3ccedd1b5b66084f091b82eb918563d3252f5c38393919f493c3d33ad3cb38b6"
  - event_id: b2c4d6e8-1a3c-4e5f-9b7d-2f4a6c8e0b13
    intake_path: intake/2026-01-16-b2c4d6e8-1a3c-4e5f-9b7d-2f4a6c8e0b13-scheduler.md
    source_sha256: "f461d214f1169bf4914adb98850961240232c0e9c85cf6146f4fcd4172f98960"
---

# Proposal: record verified launch progress for the Acme website

## Claims & Provenance

| claim | verification | source | learned_on | true_as_of | quote | disposition |
| --- | --- | --- | --- | --- | --- | --- |
| Contact form fix is merged and on staging | verified_direct | intake/2026-01-15-3c9e5a71-2f4b-4d8e-9a1c-6b7d8e9f0a12-coder.md | 2026-01-15 | 2026-01-15 | "fix is merged and deployed to staging" | apply |
| Nightly link check found no broken links | verified_direct | intake/2026-01-16-b2c4d6e8-1a3c-4e5f-9b7d-2f4a6c8e0b13-scheduler.md | 2026-01-16 | 2026-01-16 | "found no broken links" | apply |

## Operations

```json
{"operations": [
  {"op": "append_under_heading",
   "path": "projects/example-acme-website.md",
   "expected_sha256": "2b41e3ffa6f006e4b25e5aea82e69fc3539ef35cf4957efb335b99af71d90c1e",
   "heading": "## Completed and verified",
   "text": "- 2026-01-15: Contact form fix merged and deployed to staging. (verified_direct, merged change)\n- 2026-01-16: Nightly link check on staging found no broken links. (verified_direct, job report)"}
]}
```
