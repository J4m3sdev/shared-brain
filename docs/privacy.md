# Privacy

The vault syncs to every machine and agent that uses it. Treat everything written into it as widely readable and long-lived. Intake notes are immutable, so a mistake there is hard to take back.

## Never put these in intake (or any note)

- **Secrets**: passwords, API keys, access tokens, session cookies, recovery codes, private keys or certificates, connection strings with credentials.
- **Network identifiers**: IP addresses (especially private and carrier-grade NAT ranges), internal hostnames, VPN or tailnet machine names and tailnet domains, MAC addresses, open ports tied to a specific host.
- **Personal data**: email addresses, phone numbers, home addresses, government or account numbers, health or financial details, and anything about a person they would not expect to be shared.
- **Raw dumps**: full logs, environment variable listings, config files, or chat exports. Summarise and cite instead.

## What to write instead

- Describe the thing, not its address: "the staging server", "the shared build machine", "Alex's laptop".
- Point to where a secret lives ("in the team password manager under Acme website deploy") without copying it.
- Cite a source by path or name, not by pasting sensitive content.
- When unsure, leave it out and note that the detail exists elsewhere.

## If something slips in

Rotate the secret first. Then write a new intake note flagging the problem so a human can remove the content; agents must not edit or delete intake themselves.

## Tooling

What exists today: `tools/brain_validate.py` privacy-scans every intake note and every proposal file line by line (and again with `_emphasis_` underscores blanked, so Markdown emphasis cannot hide a match), plus the administrative Markdown and any non-empty `.gitkeep` in `intake/`, and the decoded strings of frontmatter values and proposal operations (so YAML and JSON escapes cannot hide a secret), with the patterns in its `PRIVACY_PATTERNS` table. Each hit is a `privacy-<name>` error. The patterns cover IPv4 and IPv6 addresses (including the IPv6 loopback), MAC addresses, tailnet and internal hostnames (`.local`, `.lan`, `.internal`, `.intranet`, `.corp`, `.localdomain`, `home.arpa`), email addresses, credentials in URLs (also with an empty user), home folder paths that name an account (`/Users/...`, `/home/...`, `C:\Users\...`), Tailscale keys, HTTP Basic credentials, private key and PGP private key blocks, common token formats (GitHub, `sk-` style, `sk_live_`/`sk_test_` style, Google API keys, JWTs, AWS access key ids, Slack, bearer tokens), and secrets assigned to keys such as `password` or `api_key`. See [intake-spec.md](intake-spec.md#privacy-patterns) for the exact names.

Not covered by the validator:

- Canonical notes (`projects/`, `people/` and the other note folders) are intentionally not scanned. They are meant to be written only from scanned proposals, and humans may edit them directly. To check them, run the privacy lint below on the vault folder.
- The patterns catch common formats, not every secret. Agent instructions and human review still matter.

## Privacy lint

`tools/brain_lint_privacy.py` checks files before they are committed or published, with the same engine: it calls the validator's `scan_privacy`, so the patterns, the emphasis handling and what counts as fake data (such as `example.test` names) are exactly the validator's. Hits use the validator's rule ids, `privacy-<name>`.

```sh
python3 tools/brain_lint_privacy.py                    # every git-tracked file (what CI runs)
python3 tools/brain_lint_privacy.py --staged           # the staged blobs, for a pre-commit hook
python3 tools/brain_lint_privacy.py --staged --fail-on-skip  # stop sync on incomplete scans
python3 tools/brain_lint_privacy.py docs/ README.md    # just these files or folders
python3 tools/brain_lint_privacy.py --root ~/my-brain  # another folder, such as a vault
python3 tools/brain_lint_privacy.py --json             # one JSON document
```

- **What is scanned.** By default, the working-tree copy of every file `git ls-files` lists (run from the top of the work tree). `--staged` reads the staged content of added, copied, modified, renamed and type-changed files from the index, and the staged copy of `.brain-privacy-allow` too, so an unstaged edit cannot hide or fake a hit or widen the allow-list. Outside a git work tree, or without git, it walks the folder instead and skips `.git`, `__pycache__`, `.venv`, `venv`, `node_modules`, the `.pytest_cache`, `.ruff_cache` and `.mypy_cache` folders, `pr1-*` folders, `*.pyc` files and `.DS_Store`. A folder the walk cannot list is reported as `walk-failed` (exit `2`), so an incomplete scan never looks clean.
- **File names.** Each path is scanned too, including the paths of files whose content is skipped (a symlink, also one given as a path argument or a symlinked folder met in a walk, which is never entered; a file over 1 MiB, also when staged): a file name that matches a privacy pattern or contains a deny-list term is a finding (`privacy-<name>` or `deny-term`, line `0`). The key and token patterns, and MAC addresses, are also tried right after each `-`, `_`, `.`, `/` or space in a path, so a key or a MAC address glued to a dated file name is found.
- **What is skipped.** Binary files (any NUL byte, so UTF-16 text too), files over 1 MiB, symlinks (never followed, nor any folder on the way when reading below the root), and anything that is not a regular file. The JSON `skipped` counts say how many of each. Lines longer than 20000 characters are scanned in overlapping pieces rather than skipped. Text that is not UTF-8 is scanned with the bad bytes replaced.
- **Output.** `<path>:<line>: [<rule>]` per finding on stdout and a summary on stderr. It never prints the matched text or a deny-list term. A path that matches a privacy pattern or contains a deny-list term is shown as `(redacted:<8 hex digits>)` (the start of the SHA-256 of the path) in findings, errors and JSON, so you can still tell findings apart. `--json` prints `{"ok", "exit_code", "mode", "scanned", "skipped", "findings", "errors"}`, each finding or error being `{"path", "line", "rule"}`.
- **Exit codes.** `0` clean, `1` findings, `2` a usage or setup error (the run is refused and nothing is scanned) or an internal error (`brain_lint_privacy: internal error (<ExceptionClass>)`, never a traceback).

### Local deny-list

Put terms that must never be committed, such as real names, hostnames or account names, one per line, in `.brain-privacy-deny.local` at the repo root (or pass `--deny-file PATH`). Blank lines and lines starting with `#` are ignored. Each term matches as a case-insensitive substring anywhere in a line, so prefer distinctive terms. The file is listed in `.gitignore` and is never scanned itself. A missing default file is fine. The run is refused when the deny-list is tracked by git (staged counts, and so does one deleted from the working tree but still in the index), when it lies inside the work tree but is not git-ignored (the check resolves symlinked folders on the way to `--deny-file` before applying any `..` after them, as the system does, so a path through a symlink to a folder in the work tree, also `alias/../name`, counts as inside), or when it is a symlink, unreadable or not UTF-8.

### Allow-list

`.brain-privacy-allow` (tracked, at the repo root) is for the few files that must spell out what the patterns match: the pattern source in `tools/brain_validate.py` and the pattern descriptions in the specs. Each entry is `<path> <privacy-rule> <count>  # reason` and allows exactly `<count>` lines with hits of that one rule in that one file. If the number of hit lines differs, the entry allows nothing: every hit is reported, plus `allow-count` at the entry. In a full scan (tracked files or a walk) an entry whose file was not scanned is reported too. A reason is required, `deny-term` cannot be allowed, and a malformed entry refuses the run. Tests do not need entries: they build privacy-looking strings at runtime.

### Pre-commit hook (opt-in)

`tools/pre-commit-hook.sh` runs `python3 tools/brain_lint_privacy.py --staged` from the top of the work tree. Install it in your clone with:

```sh
ln -s ../../tools/pre-commit-hook.sh .git/hooks/pre-commit
```

or, if you keep your hooks in a folder of your own, set `git config core.hooksPath <folder>` and have that folder's `pre-commit` file run `tools/pre-commit-hook.sh`. `git commit --no-verify` skips the hook once; CI still runs the full lint.

### Lint rule ids

| Rule | Exit | Meaning |
| --- | --- | --- |
| `privacy-<name>` | 1 | A validator privacy pattern matched (names in [intake-spec.md](intake-spec.md#privacy-patterns)). |
| `deny-term` | 1 | A line contains a term from the local deny-list. |
| `allow-count` | 1 | An allow-list entry's count does not match, or its file was not scanned. |
| `unreadable` | 1 | A file could not be read (for example, permission denied). |
| `skipped-<reason>` | 1 | With `--fail-on-skip`, each file counted in `skipped` is also a finding at line 0. By default skips only affect the counts. |
| `deny-file-tracked` | 2 | The deny-list file is tracked by git. |
| `deny-file-not-ignored` | 2 | The deny-list file is inside the work tree but not git-ignored. |
| `deny-file-missing` | 2 | The file given with `--deny-file` does not exist. |
| `deny-file-invalid` | 2 | The deny-list is a symlink, unreadable, not a regular file, over 1 MiB or not UTF-8. |
| `allow-file-invalid` | 2 | An allow-list entry is malformed, has no reason, names an unknown rule or repeats an entry. |
| `root-missing` | 2 | `--root` is not a folder. |
| `git-unavailable` | 2 | `--staged` outside a git work tree or without git. |
| `git-failed` | 2 | A Git command failed, a staged path disappeared, or the returned blob data was incomplete or inconsistent. |
| `path-missing` | 2 | A path argument does not exist. |
| `walk-failed` | 2 | Outside git, a folder could not be listed, so the scan is incomplete. |
