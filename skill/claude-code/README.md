# Using the brain skill with Claude Code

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
