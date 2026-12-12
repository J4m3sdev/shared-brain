# Shared Brain | local retrieval

Stage 1 is ready for review on the local feature branch. No remote publication,
live cache deployment, automatic rebuild or publisher change is part of this stage.

- Run the checks in AGENTS.md, plus the isolated query and existing-vault tests.
- Review docs/query.md for the policy boundary, rebuild command and freshness checks.
- Use synthetic fixtures only. Local policy and derived data stay outside the repo.
- Before rollout, the host owner must approve per-reader path grants, storage
  permissions and the rebuild trigger. Verify the new names again after publication.
