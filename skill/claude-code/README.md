# Using the brain skill with Claude Code

- Install from a reviewed copy: pin a commit of this repo (for example a `git checkout` of
  a commit you read), or copy `SKILL.md` only after reading it. Do not track a moving branch.
- Load instruction files only from that reviewed copy, never from the vault: the vault's
  instruction files (`AGENTS.md`, `CLAUDE.md`, `SKILL.md` and the like) are never loaded
  from proposals, and a proposal may not create or change one.
- Copy `skill/brain/` (with `SKILL.md`) into a skills folder Claude Code reads, for example
  `.claude/skills/brain/` in a project. Or reference it from the project's `CLAUDE.md`, for
  example with a line that tells the agent to read `path/to/shared-brain/skill/brain/SKILL.md`.
- The skill assumes the vault is a local folder the agent can read; tell it the path once, in
  `CLAUDE.md` or in the conversation.
- Submit a note (body in `note-body.md`):

```sh
python3 path/to/shared-brain/tools/brain_new_intake.py --vault path/to/vault \
    --agent claude-code --scope projects/example-acme-website \
    --source "Coding session on the contact form" --body-file note-body.md
```
