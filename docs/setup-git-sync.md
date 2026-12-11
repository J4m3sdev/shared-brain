# Sync with a private git remote (alternative)

[Obsidian Sync](setup-obsidian-sync.md) is the recommended way to sync a shared-brain vault. This guide is the alternative: the vault is a git repository, every machine has a clone, and they all pull from and push to one **private** remote. It suits headless agent machines that already use git, and it gives you full history for free. How to point each kind of agent at the vault is in [agent-hosts.md](agent-hosts.md).

## Private, always

The remote must be private, and stay private: never a public repository, never a public fork, never a mirror anyone else can read. Intake notes record what your agents learned while working, so they can hold work context about people, projects and plans even when they pass every privacy check. Give access only to the people and machines that need it, use one deploy key or token per machine with access to this repository only, and revoke a machine's key when you retire it.

The vault repository is separate from your checkout of shared-brain itself: the tools live in the shared-brain checkout, the notes in the vault repository.

## Roles: one publisher, many create-only writers

The same rule as for any sync applies (see [setup-obsidian-sync.md](setup-obsidian-sync.md#roles-one-publisher-many-create-only-writers)): **one machine owns canonical writes.**

- The **publisher machine** runs the curator and `tools/brain_publish.py`, and is the only machine that commits proposals, canonical notes, `_index/`, `_meta/publish-ledger.jsonl` and `intake/RECEIPTS.md`.
- **Agent machines** only commit new intake notes, written with `tools/brain_new_intake.py`. Every intake file name holds a fresh uuid, so two machines never add the same file and intake commits never conflict.

## Set it up

1. On the publisher machine, copy the template, add a `.gitignore`, and make the first commit:

   ```sh
   cp -R path/to/shared-brain/vault-template ~/my-brain
   cd ~/my-brain
   printf '%s\n' '.obsidian/workspace*' '.obsidian/cache' '.trash/' '.tmp-*' \
       '.DS_Store' '.brain-privacy-deny.local' > .gitignore
   python3 path/to/shared-brain/tools/brain_validate.py ~/my-brain --strict
   git init
   git add -A
   git commit -m "Start the shared-brain vault"
   ```

2. Create an empty **private** repository with your git host, then push to it:

   ```sh
   git remote add origin <your-private-remote-url>
   git push -u origin HEAD
   ```

3. On each agent machine, clone it and validate the clone:

   ```sh
   git clone <your-private-remote-url> ~/my-brain
   python3 path/to/shared-brain/tools/brain_validate.py ~/my-brain --strict
   ```

The validator skips `.git/`, `.obsidian/` and `.trash/` at the vault root and accepts the `.gitignore` there. `.tmp-*` covers the tools' short-lived staging files in every folder (`intake/.tmp-*` and `.tmp-publish-*`); the tools create no lock files (both lock with `flock` on a folder).

## Pull and push cadence

- **Pull before** anything reads or writes the vault: before an agent starts, and above all before the curator and the publisher run, so they see every intake note that was pushed.
- **Push after**: an agent machine pushes right after it wrote intake notes; the publisher machine pushes right after a publisher run, so receipts and new notes reach the agents.
- Use `git pull --rebase`. On agent machines the local commits are only new intake notes, so a rebase always applies cleanly.

## Conflict rules

- Intake notes never conflict: each name is new and unique.
- Only the publisher machine commits canonical notes, `_index/`, the ledger, `intake/RECEIPTS.md` and proposals. If anything else ever changes one of those files, **the publisher machine's version wins**: on the other machine, abort the rebase (`git rebase --abort`), put the file back to the remote version with `git fetch` and `git restore --source=origin/main -- <path>` (use your branch name), and pull again.
- **Never force-push**, and never rewrite pushed history: the ledger is append-only, and a rewrite could drop receipts or bring back a proposal that was already applied. If your git host can protect the branch against force pushes, turn that on.
- If a push is rejected because the remote moved on, `git pull --rebase` and push again.

## Automated sync for headless agents

On an agent machine, run a small script from a scheduler: commit the new intake notes, rebase on the remote, push. A lock keeps two runs from overlapping (here a lock folder, which works on Linux and macOS alike; it lives outside the vault, and a run that was killed may leave it behind, so remove it by hand if no run is active). The script refuses to commit anything but new intake notes.

```sh
#!/bin/sh
# brain-sync-agent.sh: share this machine's new intake notes, fetch everything else.
set -eu
VAULT="$HOME/my-brain"
LOCK="${TMPDIR:-/tmp}/brain-sync-agent.lock"
mkdir "$LOCK" 2>/dev/null || exit 0      # a previous run is still going
trap 'rmdir "$LOCK"' EXIT
trap 'exit 1' INT TERM
cd "$VAULT"
git add -- intake/
if git diff --cached --name-status | grep -qv '^A[[:space:]]intake/[^/]*\.md$'; then
  echo "brain-sync: refusing; something other than new intake notes is staged" >&2
  exit 1
fi
if ! git diff --cached --quiet; then
  git commit --quiet -m "intake: new notes"
fi
git pull --rebase --quiet
git push --quiet
```

Run it every few minutes, for example with cron:

```sh
*/10 * * * * /path/to/brain-sync-agent.sh >/dev/null 2>&1
```

Or with a systemd user timer (`~/.config/systemd/user/brain-sync.service` and `brain-sync.timer`, then `systemctl --user enable --now brain-sync.timer`):

```ini
# brain-sync.service
[Service]
Type=oneshot
ExecStart=/path/to/brain-sync-agent.sh

# brain-sync.timer
[Timer]
OnBootSec=2min
OnUnitActiveSec=10min

[Install]
WantedBy=timers.target
```

On macOS, a launchd agent with `ProgramArguments` set to the script and `StartInterval` set to `600` does the same.

Keep the commit message generic (as above): never put a host name, user name or anything else about the machine in it, because the history is shared with every clone.

## The publisher machine

The publisher machine pulls, runs the curator and the publisher, checks, and pushes. A sketch for a scheduled job (the curator step is whatever you use to run an agent with [curator/CURATOR.md](../curator/CURATOR.md)):

```sh
#!/bin/sh
set -eu
BRAIN="$HOME/shared-brain"                # your reviewed checkout of the tools
cd "$HOME/my-brain"
git pull --rebase --quiet
# ... run the curator here ...
status=0
python3 "$BRAIN/tools/brain_publish.py" --vault "$HOME/my-brain" || status=$?
[ "$status" -le 1 ] || exit "$status"     # 1: a proposal failed and was recorded; 2: stop
python3 "$BRAIN/tools/brain_lint_privacy.py" --root "$HOME/my-brain"
git add -A
git diff --cached --quiet || git commit --quiet -m "publish: notes, proposals and receipts"
git push --quiet
```

Before every push from any machine, two checks are worth running (the script above runs the first, and stops on a finding):

- `python3 path/to/shared-brain/tools/brain_lint_privacy.py --root ~/my-brain` scans every tracked file of the vault repository with the privacy patterns, canonical notes included (the validator itself does not privacy-scan canonical notes). Exit `1` means a finding: fix it before pushing.
- `python3 path/to/shared-brain/tools/brain_validate.py ~/my-brain --strict` checks the whole vault. A proposal that was rejected as `invalid` keeps its findings until the curator or a human removes or fixes it, so read the findings rather than blocking every push on them.

Approvals happen on the publisher machine too (`--proposal <file> --approve <proposal_id> --approved-by <slug>`, see [publisher.md](publisher.md)), followed by a commit and a push.

## Backup and recovery

The remote and every clone hold the full history, so a bad change can be undone with a new commit that reverts it (never by rewriting history). Keep an occasional archive of the remote as well, in case the host or the account is lost. When you restore, restore the whole vault at one commit: the ledger, the notes and the proposal `status:` lines belong together. Then run the validator and `tools/brain_publish.py --vault ~/my-brain --dry-run` before you push again.
