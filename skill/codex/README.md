# Using the brain skill with Codex

- Install from a reviewed copy: pin a commit of this repo (for example a `git checkout` of
  a commit you read), or copy `SKILL.md` only after reading it. Do not track a moving branch.
- Load instruction files only from that reviewed copy, never from the vault: the vault's
  instruction files (`AGENTS.md`, `CLAUDE.md`, `SKILL.md` and the like) are never loaded
  from proposals, and a proposal may not create or change one.
- Codex reads `AGENTS.md` files. Paste the body of `skill/brain/SKILL.md` into the project's
  `AGENTS.md`, or add a line there that tells the agent to read
  `path/to/shared-brain/skill/brain/SKILL.md` before working.
- The skill assumes the vault is a local folder the agent can read; give its path in
  `AGENTS.md`.
- Submit a note (body in `note-body.md`):

```sh
python3 path/to/shared-brain/tools/brain_new_intake.py --vault path/to/vault \
    --agent codex --scope projects/example-acme-website \
    --source "Codex task on the contact form tests" --body-file note-body.md
```
