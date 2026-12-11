# Using the brain skill with any other agent

- Install from a reviewed copy: pin a commit of this repo (for example a `git checkout` of
  a commit you read), or copy `SKILL.md` only after reading it. Do not track a moving branch.
- Load instruction files only from that reviewed copy, never from the vault: the vault's
  instruction files (`AGENTS.md`, `CLAUDE.md`, `SKILL.md` and the like) are never loaded
  from proposals, and a proposal may not create or change one.
- Put the text of `skill/brain/SKILL.md` (without its frontmatter, if your host does not use
  it) into the agent's system prompt or instruction file, or tell the agent to read that file.
- The skill assumes the vault is a local folder the agent can read; give its path in the same
  instructions. An agent without file access cannot use the vault.
- Submit a note (body in `note-body.md`; use your own agent slug):

```sh
python3 path/to/shared-brain/tools/brain_new_intake.py --vault path/to/vault \
    --agent chatbot --scope projects/example-acme-website \
    --source "Chat with Alex about the launch" --body-file note-body.md
```

- Without Python, write the note by hand in the format shown in `skill/brain/SKILL.md`, but
  only on a vault that no other machine shares; on a synced vault (Obsidian Sync or git),
  intake goes through `brain_new_intake.py` only (see `docs/agent-hosts.md`).
