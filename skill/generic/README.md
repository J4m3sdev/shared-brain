# Using the brain skill with any other agent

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

- Without Python, write the note by hand in the format shown in `skill/brain/SKILL.md`.
