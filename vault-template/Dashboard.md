---
title: Dashboard
type: dashboard
---

# Dashboard

These views need the Obsidian Dataview plugin. Without it they render as code blocks, which is harmless.

## Active projects

```dataview
TABLE status, verification_state, updated
FROM "projects"
WHERE type = "project" AND status = "active"
SORT updated DESC
```

## Projects needing verification

```dataview
LIST
FROM "projects"
WHERE verification_state != "verified_direct"
```

## Recently updated notes

```dataview
TABLE type, updated
FROM "projects" OR "decisions" OR "research" OR "playbooks"
SORT updated DESC
LIMIT 15
```
