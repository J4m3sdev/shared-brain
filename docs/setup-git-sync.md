# Sync with a private git remote (alternative)

[Obsidian Sync](setup-obsidian-sync.md) is the recommended way to sync a shared-brain vault. This guide is the alternative: the vault is a git repository, every machine has a clone, and they all pull from and push to one **private** remote. It suits headless agent machines that already use git, and it gives you full history for free. How to point each kind of agent at the vault is in [agent-hosts.md](agent-hosts.md).

## Private, always

The remote must be private, and stay private: never a public repository, never a public fork, never a mirror anyone else can read. Intake notes record what your agents learned while working, so they can hold work context about people, projects and plans even when they pass every privacy check. Give access only to the people and machines that need it, use one deploy key or token per machine with access to this repository only, and revoke a machine's key when you retire it.

The vault repository is separate from your checkout of shared-brain itself: the tools live in the shared-brain checkout, the notes in the vault repository.

## Roles: one publisher, many create-only writers

The same rule as for any sync applies (see [setup-obsidian-sync.md](setup-obsidian-sync.md#roles-one-publisher-many-create-only-writers)): **one machine owns canonical writes.**

- The **publisher machine** runs the curator and `tools/brain_publish.py`, and is the only machine that commits proposals, canonical notes, `_index/`, `_meta/publish-ledger.jsonl`, `_meta/publish-holds.jsonl` and `intake/RECEIPTS.md`.
- **Agent machines** only commit new intake notes, written with `tools/brain_new_intake.py`. Give each distinct event a fresh UUID. When retrying one event, reuse its date, ID, agent and content.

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
- Use `git pull --rebase` and validate the combined vault before pushing.

## Conflict rules

- Distinct events use distinct IDs. A retry under another file name can still duplicate an event, even if Git reports no merge conflict.
- Only the publisher machine commits canonical notes, `_index/`, the ledger, `intake/RECEIPTS.md` and proposals. If anything else ever changes one of those files on an agent machine, **the publisher machine's version wins**. A `git pull --rebase` then stops with a conflict; put the agent machine back to the remote's state and keep only its new intake notes (`main` is your branch name):

  ```sh
  # on the agent machine: the publisher's version wins; new intake notes are kept
  (
    set -eu                                # any failure stops here, before the reset
    cd "$HOME/my-brain"
    git rebase --abort 2>/dev/null || true
    mkdir -p "$HOME/brain-pending"
    cp -p intake/*.md "$HOME/brain-pending/"
    for f in intake/*.md; do
      cmp -s "$f" "$HOME/brain-pending/${f##*/}"   # the backup must be complete
    done
    git fetch --quiet
    git reset --hard --quiet origin/main   # only after the backup and the fetch worked
    for f in "$HOME"/brain-pending/*.md; do
      [ -e "intake/${f##*/}" ] || cp -p "$f" intake/
    done
  )
  ```

  `git reset --hard` drops every local commit and every local change on that machine, which is right there: an agent machine only ever adds intake notes, and the loop puts back the ones the remote does not have yet. The reset runs only when the copy to `~/brain-pending` and the fetch both worked; if anything before it fails, the block stops with nothing reset (the parentheses keep `set -e` from closing your terminal). The agent sync script below then commits and pushes the notes as usual. Delete `~/brain-pending` once they are pushed.
- **Never force-push**, and never rewrite pushed history: the ledger is append-only, and a rewrite could drop receipts or bring back a proposal that was already applied. If your git host can protect the branch against force pushes, turn that on.
- If the remote moves before an agent can push, run the agent script again to rebase and validate the combined vault.

## Automated sync for headless agents

On an agent machine, run a small script from a scheduler (a file you create, here `brain-sync-agent.sh`; `BRAIN` is your reviewed checkout of shared-brain): stage the new intake notes, check them, commit, rebase on the remote, push. A lock keeps two runs from overlapping (here a lock folder, which works on Linux and macOS alike; it lives outside the vault, and a run that was killed may leave it behind, so remove it by hand if no run is active). Before anything is committed, every staged change must be a new regular file directly in `intake/` named like an intake note, each must pass the validator with `--strict`, and the privacy lint must pass on exactly the staged files (`--staged`) and read all of them (the lint skips a binary or oversized file, and the script treats any skip as a failure); otherwise the script stops and commits nothing. A refused note stays staged, so every later run refuses too until you fix or remove it. Before anything is pushed, the same holds for every local commit the remote does not have yet, including one made by hand or left by an earlier run: no merge commits, only new intake notes, each passing the validator and the lint; otherwise the script stops and pushes nothing (undo such a commit by hand, or use the conflict recovery above).

```sh
#!/bin/sh
# brain-sync-agent.sh: share this machine's new intake notes, fetch everything else.
set -eu
VAULT="$HOME/my-brain"
BRAIN="$HOME/shared-brain"                # your reviewed checkout of the tools
LOCK="${TMPDIR:-/tmp}/brain-sync-agent.lock"
mkdir "$LOCK" 2>/dev/null || exit 0      # a previous run is still going
trap 'rmdir "$LOCK"' EXIT
trap 'exit 1' INT TERM
refuse() { echo "brain-sync: refusing: $1; nothing pushed" >&2; exit 1; }
NOTE='intake/[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}-[a-z0-9][a-z0-9-]*[.]md'
# Accept only additions of regular intake notes. grep must find no bad line (exit 1).
only_new_notes() {
  rc=0
  printf '%s\n' "$1" | LC_ALL=C grep -vE "^$|^:000000 100644 0+ [0-9a-f]+ A[[:space:]]$NOTE\$" >/dev/null || rc=$?
  [ "$rc" -eq 1 ]
}
lint() {
  python3 "$BRAIN/tools/brain_lint_privacy.py" --root "$VAULT" --fail-on-skip "$@" >&2
}
cd "$VAULT"
git add -- intake/
staged=$(git write-tree)
changes=$(git diff --cached --raw --no-renames --no-abbrev) || refuse "cannot read staged changes"
if [ -n "$changes" ]; then
  only_new_notes "$changes" || refuse "something other than new intake notes is staged"
  names=$(git diff --cached --name-only) || refuse "cannot list staged notes"
  for f in $names; do
    python3 "$BRAIN/tools/brain_validate.py" --strict "$f" >&2 ||
      refuse "$f does not pass the validator"
  done
  lint --staged || refuse "the privacy lint did not pass on the staged notes"
  git commit --quiet -m "intake: new notes"
  committed=$(git rev-parse 'HEAD^{tree}')
  [ "$committed" = "$staged" ] || refuse "the commit differs from the scanned tree"
fi
git fetch --quiet
# Check Git's own exit status. A failed read must never look like empty history.
base=$(git rev-parse '@{upstream}') || refuse "cannot read the upstream branch"
merges=$(git rev-list --merges "$base..HEAD") || refuse "cannot check for local merges"
[ -z "$merges" ] || refuse "a local merge commit is not on the remote"
git rebase --quiet "$base"
tip=$(git rev-parse HEAD) || refuse "cannot read the local branch"
history=$(git log --raw --no-renames --no-abbrev --format= "$base..$tip") ||
  refuse "cannot check local history"
only_new_notes "$history" || refuse "a local commit changes something other than new intake notes"
OUTGOING=$(git log --name-only --format= "$base..$tip") || refuse "cannot list outgoing notes"
git diff --quiet "$tip" -- || refuse "local changes do not match the commit"
for f in $OUTGOING; do
  python3 "$BRAIN/tools/brain_validate.py" --strict "$f" >&2 ||
    refuse "$f does not pass the validator"
  # A clean Git status can hide a content filter or line-ending conversion.
  blob=$(git rev-parse "$tip:$f")
  raw=$(git hash-object --no-filters -- "$f")
  [ "$raw" = "$blob" ] || refuse "$f differs from the committed bytes"
done
[ -z "$OUTGOING" ] || lint $OUTGOING || refuse "the privacy lint did not pass on a local commit"
python3 "$BRAIN/tools/brain_validate.py" "$VAULT" --strict >&2 ||
  refuse "the combined vault failed validation after rebase"
branch=$(git symbolic-ref --short HEAD)
remote=$(git config --get "branch.$branch.remote")
ref=$(git config --get "branch.$branch.merge")
git push --quiet --no-follow-tags -- "$remote" "$tip:$ref"
```

The final check catches conflicts across machines that Git can merge cleanly. For example, two agents might retry one event with different file names. A `duplicate-event-id` stops the push and leaves the rebased commit local. Review both notes before retrying. Keep one submission for a genuine retry. If the events are distinct, recreate the unpublished one with a fresh ID. Run the script again so it checks the combined vault before pushing.

Both scripts push only the checked commit to its configured upstream branch and leave local tags alone. Run one job per clone and keep the checkout idle during sync. Both lint exactly the staged files with `--fail-on-skip` before they commit, so a staged file that a privacy hook (or the lint) would skip, such as a binary or a file over 1 MiB, stops the script before anything is committed; the file stays staged for you to review. If a hook changes the scanned tree, the commit stays local for review and is not pushed. If a history check fails (a Git command that reads the upstream branch, the local commits or their history exits with an error), the script stops with a `brain-sync:` message and pushes nothing: fix the Git error and rerun the checks.

The agent compares each outgoing note with its committed bytes before pushing. Keep intake files byte-for-byte identical across clones. If the check fails, review Git content filters and line-ending settings. A conversion can change the bytes covered by a privacy scan or a proposal's source hash.

If you keep a local deny-list, add `--deny-file "$BRAIN/.brain-privacy-deny.local"` to the lint line.

Run it every few minutes, for example with cron:

```sh
*/10 * * * * /path/to/brain-sync-agent.sh >/dev/null 2>&1
```

Or with a systemd user timer (two files you create, `~/.config/systemd/user/brain-sync.service` and `brain-sync.timer`, then `systemctl --user enable --now brain-sync.timer`):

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

The publisher machine pulls, runs the curator and the publisher, checks, and pushes. A sketch for a scheduled job (a file you create; the curator step is whatever you use to run an agent with [curator/CURATOR.md](../curator/CURATOR.md)):

```sh
#!/bin/sh
# brain-sync-publisher.sh: publish, check everything that will be pushed, push.
set -eu
BRAIN="$HOME/shared-brain"                # your reviewed checkout of the tools
VAULT="$HOME/my-brain"
stop() { echo "brain-sync: $1; nothing pushed" >&2; exit 1; }
cd "$VAULT"
git pull --rebase --quiet
# The staged scan cannot check the contents of earlier commits. Check Git's own exit
# status: a failed read must never look like matching history.
base=$(git rev-parse '@{upstream}') || stop "cannot read the upstream branch"
head=$(git rev-parse HEAD) || stop "cannot read the local branch"
[ "$head" = "$base" ] || stop "review unpushed commits before running the publisher"
# ... run the curator here ...
python3 "$BRAIN/tools/brain_publish.py" --vault "$VAULT"   # exit 1 or 2: stop, push nothing
git add -A
staged=$(git write-tree)
python3 "$BRAIN/tools/brain_lint_privacy.py" --root "$VAULT" --staged --fail-on-skip
python3 "$BRAIN/tools/brain_validate.py" "$VAULT" --strict
original=$(git rev-parse "$base^{tree}")
[ "$staged" != "$original" ] || exit 0
git commit --quiet -m "publish: notes, proposals and receipts"
tip=$(git rev-parse HEAD) || stop "cannot read the new commit"
committed=$(git rev-parse "$tip^{tree}") || stop "cannot read the new commit"
parents=$(git rev-list --parents -n 1 "$tip") || stop "cannot check the commit's history"
[ "$committed" = "$staged" ] && [ "$parents" = "$tip $base" ] ||
  stop "commit differs from the scanned tree or expected history"
branch=$(git symbolic-ref --short HEAD)
remote=$(git config --get "branch.$branch.remote")
ref=$(git config --get "branch.$branch.merge")
git push --quiet --no-follow-tags -- "$remote" "$tip:$ref"
```

The script stops (`set -e`) and pushes nothing when anything goes wrong:

- `brain_publish.py` exits `1` (a proposal failed: `stale_hash`, `invalid`, `audit_failed` or `apply_failed`) or `2` (a run-level problem, such as a rollback that could not undo everything). Read its output and fix the cause by hand before the next run; a proposal rejected for a privacy finding still holds the private text, so remove or fix that file before anything is pushed.
- The privacy lint checks staged files, including canonical notes and new proposals. With `--fail-on-skip`, an unscanned file such as a binary attachment or a file over 1 MiB stops the job before commit and push. Review the reported paths locally. Keep unreviewed files out of Git.
- The validator checks the whole vault with `--strict`; a rejected proposal that still has findings stops the push until a human removes or fixes it.

If the job finds unpushed commits, including a commit left by a previous failed push, it stops for manual review. Check all outgoing commits and validate the combined vault before retrying a push. If a check fails before commit, staged files stay staged. Resolve the finding, run the staged privacy check and strict validator again and finish the reviewed commit and push before restarting the job. A ledger larger than 1 MiB also requires manual review because it exceeds the scanner's file limit. Keep the ledger intact.

Approvals happen on the publisher machine too (`--proposal <file> --approve <proposal_id> --approved-by <slug>`, see [publisher.md](publisher.md)), followed by a commit and a push.

## Backup and recovery

The remote and every clone hold the full history, so a bad change can be undone with a new commit that reverts it (never by rewriting history). Keep an occasional archive of the remote as well, in case the host or the account is lost. When you restore, restore the whole vault at one commit: the ledger, the notes and the proposal `status:` lines belong together. Then run `python3 path/to/shared-brain/tools/brain_validate.py ~/my-brain --strict` and `python3 path/to/shared-brain/tools/brain_publish.py --vault ~/my-brain --dry-run` before you push again.
