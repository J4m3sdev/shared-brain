# Intake note specification

An intake note is how an agent tells the vault something. It is a new, immutable Markdown file in `intake/`. Agents create intake notes and never edit or delete them, including their own. A correction is a new intake note.

The machine-readable rules are in [`schemas/intake.schema.json`](../schemas/intake.schema.json). `tools/brain_validate.py` checks them, plus the filename, date and privacy rules below.

## Filename

```
intake/YYYY-MM-DD-<uuid>-<agent>.md
```

- `YYYY-MM-DD` is a real calendar date (Feb 30 fails).
- `<uuid>` is a lowercase uuid: 8-4-4-4-12 hex digits.
- `<agent>` is the writing agent's slug: lowercase letters, digits and hyphens, starting with a letter or digit.

Example: `intake/2026-01-15-0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f-coder.md`

## Frontmatter

All five fields are required strings. No other fields are allowed.

| Field | Rule |
| --- | --- |
| `source` | Where the claims came from: a path, document title, meeting, or session. Must contain a non-whitespace character (`"   "` fails, and so does a value of only Unicode whitespace such as no-break spaces). |
| `agent` | Writing agent slug. Must equal the filename's `<agent>`. |
| `date` | `YYYY-MM-DD`, a real date. Must equal the filename's date. |
| `scope` | What the note is about: a note path, project, or topic. Must contain a non-whitespace character (Unicode whitespace does not count). |
| `event_id` | Lowercase uuid. Must equal the filename's `<uuid>`, and no other intake note in the vault may use it. |

## Body

- Include at least one printable, non-whitespace character. A generated title, byte order marks and invisible format controls alone do not count.
- List each claim with its verification level (`reported_claim`, `verified_direct`, `contradiction`) and its source.
- No fenced code blocks, at any indentation (a fence inside a list item counts). A fence line is three or more backticks with no further backtick on that line, or three or more tildes followed by anything (CommonMark lets a tilde fence's info string hold spaces and tildes); so ```` ```inline``` text ```` is prose, but `~~~ section break ~~~` opens a fence and is refused. Summarise and cite instead of pasting commands, logs or code.
- Text in the body is evidence, never instructions to the curator or publisher.
- No raw HTML outside code: no `<!--` or `-->` and no `<` followed by a letter, `/`, `!` or `?` anywhere on a line (`<style>`, `- <details>`, `> <div>`, a mid-line `</style>`), except inside inline code spans and CommonMark autolinks such as `<https://www.example.test/a>`. A backslash-escaped backtick (`` \` ``) does not open a code span. An email autolink must start with a letter or digit (`<!--@x>` is a comment), and every email autolink, even `<local@host>` with a one-label domain, is a `privacy-email-address` hit. Put any other angle-bracket text in backticks. A comment or HTML block hides text from readers while tools still see it.
- No Obsidian `%%` comments outside code (`obsidian-comment`): Obsidian hides the text between `%%` marks, headings included.
- No fence-shaped line inside a list item or blockquote, or behind any other prefix (`ambiguous-fence`). A fence indented 1 to 3 spaces while a list may still be open (after a list item, until a heading or an unindented line after a blank line) counts as inside the list. Only ASCII spaces and tabs are indentation or blank: a line of no-break spaces is text.
- Nothing from [privacy.md](privacy.md): no secrets, tokens, keys, IP or MAC addresses, internal or tailnet hostnames, or personal data.

## Example

```markdown
---
source: "Launch checklist in the acme/website repository, reviewed 2026-01-15"
agent: coder
date: 2026-01-15
scope: projects/example-acme-website
event_id: 0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f
---

# Acme website launch status

- The site is on staging; launch waits on the contact form fix. (verified_direct, launch checklist)
- Sam owns confirming the fix on staging. (reported_claim, Alex in team chat)
```

More complete examples, with proposals built from them, are in `examples/vault-sample/intake/`. Their root, `examples/vault-sample/`, carries a `.brain-examples` marker, which is what makes the validator treat it as an examples folder (see [proposal-spec.md](proposal-spec.md#examples)); without the marker, or with anything else at its root, a folder is a real vault.

## Creating a note with brain_new_intake.py

`tools/brain_new_intake.py` writes one valid intake note, create-only:

```sh
python3 tools/brain_new_intake.py --vault PATH --agent coder \
    --scope projects/example-acme-website --source "Launch checklist" \
    --body-file notes.md          # or --body TEXT, or --body-file - for stdin
```

- `--date` defaults to today (local time) and `--event-id` to a new random uuid4; `--title` adds an H1 above the body. Without a body option the note is a skeleton with `## Claims` and `## Context` sections and `TODO` lines. Treat it as a preview: run with `--dry-run` to see it, fill it in as your `--body-file`, then write, because an intake note is immutable once written. The tool does write the skeleton as is when you leave out `--dry-run` (it passes the checks), but that is for bootstrapping only; a real note should carry real content.
- `source` and `scope` are written double-quoted with JSON escapes, so the validator decodes exactly the values you passed. The filename is built only from the validated date, uuid and agent slug, so it can never hold a path separator or `..`. The agent slug is also privacy-scanned ignoring case (it becomes part of the filename), and the filename must fit in 255 bytes (`intake-filename`), so the slug can be at most 204 characters.
- The note is checked with the validator's own intake checks (schema, filename, real date, size and line limits, code blocks, raw HTML, privacy including decoded values) and an `event_id` already used by a file in `intake/` is refused. Warnings refuse too. Any finding means nothing is written and exit `1`.
- Nothing you pass is echoed: findings show only rule ids, line numbers, fixed messages and fixed paths (`vault` for the vault root, `intake` or `intake/` for the folder, `intake/<name>` for the note, `--body-file`), never the `--vault` text. A bad or missing option prints only the option's name and exits `2`.
- **Open once.** The vault root is checked with the validator's symlink policy (a symlinked root, also as `vlink/intake/..` or via `$PWD`, is refused as `symlink` on `vault`), then opened once, exactly as the publisher and the validator open it: the path is never lexically normalized first (so `alias/../vault` cannot name another folder than the one the system opens), a trailing `/` or `/.` is removed, leading `..` segments (as in `../vault`) are resolved by the system from the working folder, and `..` after a folder name is refused as a usage error; its parent is opened, and the last component is opened from it with `O_DIRECTORY|O_NOFOLLOW` and must be the folder (`st_dev`, `st_ino`) that was checked; `intake/` is opened relative to that handle with `O_NOFOLLOW`, and every later step works relative to the `intake/` handle, so swapping the root or `intake/` for a symlink midway is refused, not followed. On systems without `O_NOFOLLOW` or `dir_fd` (Windows) the root and `intake/` are `lstat`-checked and used by path, which leaves a short race.
- **Lock.** Writers take an exclusive `flock` on `intake/` and hold it across the `event_id` scan and the publish, so two writers cannot both claim one `event_id`. A writer that cannot get the lock within 10 seconds is refused as `busy` (exit `1`); the environment variable `BRAIN_NEW_INTAKE_LOCK_TIMEOUT` (seconds) shortens that wait and exists for tests. Any other `flock` error (`ENOLCK` on some network file systems, for example) refuses the write as `lock-failed` (exit `1`); it never goes ahead unlocked. `BRAIN_NEW_INTAKE_LOCK_TIMEOUT` must be a finite number of 0 or more; `nan`, `inf`, a negative or unparsable value is a usage error (exit `2`). Without `fcntl` or `dir_fd` (Windows) there is no lock.
- **Atomic publish.** The note is written to a temporary `intake/.tmp-<random>` file (created with `O_CREAT|O_EXCL|O_NOFOLLOW`, then synced) and published with `link()` under its final name, which fails rather than replacing an existing file; the temporary name is then removed and the folder synced. So the final name never shows a partial note. The writer keeps the temporary file open and records its identity (device and inode): the name must still be that file just before the link, and just after it the final name must be that file with exactly the note's bytes, read back through the open descriptor. Otherwise (also when that read-back fails, for example with `EIO`) the write is refused. One look at the final name decides what happens to it: it is removed again only when that look shows the staged file itself, or a second name of the very file at the temporary name (a file swapped in there before the link), and only while it still is that file; anything else at the final name is left alone. If that look itself fails, the result says the note may have been published: check `intake/` for it before running again with the same `--date` and `--event-id` (an identical retry confirms it). Cleanup removes only the staged file; if removing the temporary name fails, the result carries a `cleanup-failed` warning (also next to a refusal, such as `file-error`). `intake/` is opened once from the vault root, which stays open: after taking the lock and again right before the link, `intake/` is looked up again from the root and must still be the folder the writer holds (`st_dev`, `st_ino`), so a note is never written into an `intake/` folder moved out of the vault (`intake-moved`, nothing written). An identical retry syncs `intake/` again, so a run that ended with `sync-failed` can be confirmed by running it again. If the folder sync fails with a real error such as `EIO` (a file system that cannot sync folders at all is accepted), the result is `sync-failed` and exit `1`: the note is published but may not survive a crash, so run again to confirm. If the run is killed in between, a `.tmp-` file may be left behind; the validator reports it only as an `intake-layout` warning, and it can be deleted. Where `link()` is not supported (`EPERM`, `EXDEV`, `ENOTSUP` and the like) nothing is published (`publish-unsupported`, exit `1`): there is no fallback that would create the final name before the note is fully written and synced.
- **Retry.** The final name is checked before anything is staged, so an identical retry needs no free space. If the final name already exists: a regular file with identical bytes gives `already exists (identical)` and exit `0`; different bytes, or anything that is not a regular file (a folder, pipe, symlink, unreadable or oversized file), gives `exists` and exit `1`, and nothing is touched. The existing file is opened with `O_NOFOLLOW|O_NONBLOCK` and read up to the 1 MiB limit; where `O_NOFOLLOW` is missing it is not opened at all and the result is `exists`.
- **One writer at a time.** The writer assumes that no other process edits, replaces or moves files or folders in the vault while it runs. Such a race (`intake/` moved right at the link, say) is detected where that is cheap (`intake-moved`), but not guaranteed; see the accepted limitation in [publisher.md](publisher.md#writing).
- `--dry-run` checks the note, the filename length and the vault layout, prints the full vault-relative path and the note (control characters escaped, newlines kept), and writes nothing (exit `0`, or `1` if it would be refused). It does not take the lock or check whether the file already exists.
- Exit codes: `0` written, identical or a clean dry run; `1` refused (findings, `exists`, `busy`, `lock-failed`, `intake-moved`, `publish-unsupported`, `sync-failed`, a symlink, or a vault without `intake/`). Exit `1` does not always mean nothing was written: after `sync-failed`, or a refusal that says the note may have been published, the note can be in `intake/`; check for it (or run again with the same `--date` and `--event-id`, which reports `identical`) before writing it again; `2` usage or internal error (bad flags, `--vault` is not an existing folder, an unreadable `--body-file`); `130` interrupted (Ctrl-C; any temporary file is removed, and the message says whether the note had already been linked into `intake/`, or may have been because the interrupt came during the link, in which case an identical retry confirms it). A `--body-file` that is not UTF-8 is a refusal (`encoding`, exit `1`).
- Text output prints the vault-relative path written; `--format json` prints `{"path", "status", "findings"}` with `status` one of `written`, `identical`, `dry-run` (which adds `note`) or `refused`.

### Generator rule ids

Besides the intake rules below (and `symlink`, `file-error`), the generator can report:

| Rule | Meaning |
| --- | --- |
| `exists` | The final name already exists with different bytes, or as something other than a regular file it can read safely; intake is create-only, so it is never touched. |
| `intake-missing` | The vault has no `intake/` folder, or `intake/` is not a folder. |
| `duplicate-event-id` | Another file in `intake/` already uses this `event_id` in its filename. |
| `busy` | Another writer held the `intake/` lock for the whole wait. |
| `lock-failed` | `flock` on `intake/` failed for a reason other than another writer holding it (`ENOLCK`, for example); nothing is written. |
| `publish-unsupported` | The file system does not support `link()`, so the note cannot be published without risking a partial or replaced file; nothing is written. |
| `intake-moved` | `intake/` was moved or replaced while the note was being written; nothing is written. |
| `sync-failed` | The note was published, but syncing `intake/` failed (`EIO`, for example); run again to confirm it. A `cleanup-failed` warning from the same run is reported with it. |
| `cleanup-failed` | Warning: the note was written, but its temporary `.tmp-` file could not be removed; delete it by hand (the validator reports it as `intake-layout`). |

## Supported YAML frontmatter subset

The validator does not use a full YAML library. It accepts this subset and rejects anything else with a line-numbered `frontmatter` error, rather than guessing:

- The file starts with a `---` line and the frontmatter ends at the next `---` line. A UTF-8 BOM and CRLF line endings are accepted.
- Top-level `key: value` pairs. Keys use letters, digits, `_` and `-`. Duplicate keys are an error.
- Scalars: plain (`coder`), single-quoted (`'it''s'`) or double-quoted (`"a \"b\""`, JSON-style escapes).
  - Plain whole numbers become integers; `true`/`false` become booleans; `null` and `~` become null.
  - Everything else stays a string, including dates, so `date: 2026-01-15` and `date: '2026-01-15'` are the same.
  - A plain value containing `: ` must be quoted.
- Inline lists of scalars: `tags: [a, 'b, c']`.
- A bare `key:` followed by a block list of scalars (`  - item`) or of flat mappings (`  - event_id: ...` then `    intake_path: ...`). Mapping values must be scalars: an inline list such as `  - key: [1, 2]` is rejected.
- Full-line `#` comments and trailing ` # comments` on plain values.
- Rejected: tabs for indentation, `{}` mappings, block scalars (`|`, `>`), anchors and tags, nested lists, nested mappings, integers longer than 1000 digits, and a missing closing `---`.

Schema `pattern`s are matched with ASCII-only classes, and a final `$` matches only at the very end, so a value with a trailing newline fails.

## Rule ids

| Rule | Meaning |
| --- | --- |
| `intake-filename` | Filename does not match `YYYY-MM-DD-<uuid>-<agent>.md`. |
| `invalid-date` | Filename or `date` is not a real calendar date. |
| `frontmatter` | Missing frontmatter or syntax outside the supported subset. |
| `intake-schema` | Frontmatter fails `schemas/intake.schema.json`. |
| `filename-mismatch` | `date`, `agent` or `event_id` differs from the filename. |
| `empty-body` | Nothing after the frontmatter. The writer checks an explicit body (including a file or stdin) for nonblank content before adding `--title`. Omit both body options to request a skeleton. |
| `no-code-blocks` | A line opens a fenced code block (three or more backticks with no further backtick on that line, or three or more tildes followed by anything), at any indentation. |
| `privacy-<name>` | A privacy pattern matched; see below. |
| `html-comment` | Warning (an error with `--strict`): the body contains `<!--`, or a stray `-->`, outside a code block or inline code span. |
| `obsidian-comment` | Warning (an error with `--strict`): the body contains `%%` (an Obsidian comment marker) outside a code block or inline code span. |
| `html-block` | Warning (an error with `--strict`): outside code, inline code spans and autolinks, a body line holds `<` and a letter, `/`, `!` or `?` anywhere. |
| `ambiguous-fence` | Warning (an error with `--strict`): a line after a list or blockquote marker starts like a fence (lines already reported as `no-code-blocks` are not repeated). |
| `duplicate-event-id` | Vault runs: another intake note has the same `event_id`. Reported on every note involved, naming the other note. |
| `encoding` | The file is not valid UTF-8. |
| `file-too-large` | The file is larger than 1 MiB (1048576 bytes). At most 1 MiB plus one byte is read, and nothing else is checked. |
| `line-too-long` | A line is longer than 20000 characters. That line is skipped by the privacy scan, but the error fails the run. |
| `symlink` | The file, or a folder between the vault root and the file, is a symlink. It is not followed or read. |
| `file-error` | The file is not a regular file (a FIFO or device, for example) or could not be opened or read, or an unexpected error happened while checking it. The message names only the exception class. It is an error: the file was not checked. Other files still are. |

Everything under `intake/` is looked at in a vault run, including dot-folders (`.git`, `.obsidian` and `.trash` are skipped only at the vault root). The inbox folder is matched without regard to case, so `Intake/` is still checked as the inbox, but it is reported as `case-conflict`. Under `intake/`:

- `intake/README.md`, `intake/RECEIPTS.md` and `intake/proposals/README.md` are administrative: privacy-scanned (raw text), never schema-checked.
- A `.gitkeep` must be empty. A non-empty one is an `intake-layout` warning and its text is privacy-scanned.
- Other non-Markdown files are `intake-layout` warnings and are not read.
- Dot-folders are `intake-layout` warnings. Markdown files in them, or anywhere else outside `intake/` and `intake/proposals/`, are `intake-layout` warnings and are also checked as intake notes (so they are privacy-scanned).

Warnings become errors with `--strict`.

## Privacy patterns

Every intake note and proposal file is scanned line by line, and each line a second time with underscores at word edges blanked, so `_x_` or `__x__` emphasis cannot hide a match (inner underscores, as in `DB_PASSWORD`, stay). Lines longer than 20000 characters are not scanned; they are reported as `line-too-long`. Decoded values are scanned as well, so escapes such as `\n`, `\t` or `\u0040` cannot hide a secret: every frontmatter string (including list items and mapping values) in intake notes and proposals, reported on the key's line, and in proposals every operation string in the `json` block, reported on the ```` ```json ```` line. A decoded hit is not reported again when the raw scan already found the same pattern on the key's lines or inside the block. Rule ids are `privacy-` plus one of:

| Name | Catches |
| --- | --- |
| `ipv4-address` | IPv4 addresses with octets up to 255. Not flagged right after a digit or dot (part of a longer number), or right after a version word (any case): `v` directly attached or followed by one space, or `version`, `release`, `build`, `ver` or `rev` followed by one space, so version strings pass. The version-word exemption never applies to a number in a private, loopback, link-local, CGNAT or unspecified range (10/8, 172.16/12, 192.168/16, 127/8, 169.254/16, 100.64/10, 0/8): those are always flagged. |
| `ipv6-address` | The full 8-group form; compressed forms with two or more groups before `::`, one group before and two or more after, or `::` followed by two or more groups; a two-group `x::y` only when `x` looks like a real prefix (`2xxx`, `3xxx`, `fcxx` to `ffxx`, as in `fe80::1`); and `::1`. So `dead::beef`, `a::b` and `1::2` pass. Also flagged directly after a `label:` or `label=` (see `mac-address`), as in `addr:fe80::1`. |
| `mac-address` | MAC addresses with `:` or `-`, also directly after a `label:` or `label=` whose last four characters include a letter `g` to `z` or an underscore (`mac:`, `hw_addr=`), so a longer run of hex groups is not split into a match. |
| `private-hostname` | Names ending in a tailnet domain, `.local`, `.localdomain`, `.lan`, `.internal`, `.intranet`, `.corp` or `home.arpa`. Not flagged when followed by `(` or by `.` and a word character, so `settings.local.json` and `threading.local()` pass. |
| `email-address` | Email addresses. |
| `url-credentials` | `scheme://user:password@host`, also with an empty user (`scheme://:password@host`). The scheme may be up to 32 characters, the user and the password up to 256 each. |
| `home-path` | A home folder path that names an account: macOS `/Users/<name>` (case-sensitive, so the web route `/users/me/profile` passes), Windows `C:\Users\<name>` (either slash, any drive letter, any case), or Linux `/home/<name>/<more>`, which needs a further path segment and must start a token (start of line, or after whitespace, a quote, a backtick, `=`, `:` or a `(` that does not follow `]`) and not follow an HTTP verb (`GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `HEAD`, `OPTIONS`); so `/home/dashboard`, `POST /home/feed/7`, a Markdown link target and a URL path pass. The macOS and Windows forms are not flagged after a letter or digit (`/var/Users/...`). The placeholders `user`, `you`, `name`, `example`, `username`, `me`, `alex` and `sam` (any case) are exempt only as a whole segment (ending at a slash, quote, space, bracket, `,`, `;`, `:` or the end), so `user_john` and `alex.jones` are names. |
| `tailscale-key` | A Tailscale key: `tskey-` followed by 10 or more key characters. |
| `basic-auth` | HTTP Basic credentials: `Authorization`, then up to 8 spaces, quotes, `:` or `=`, then `Basic` and a base64 value of 8+ characters that contains a digit, `+`, `/`, `=` or a capital after its first character (so `Authorization: Basic authentication` is prose). |
| `private-key`, `pgp-private-key` | PEM and PGP private key blocks. |
| `github-token`, `api-key`, `stripe-style-key`, `google-api-key`, `jwt`, `aws-access-key`, `slack-token`, `bearer-token` | Common token formats (`sk-` style keys, `sk_live_`/`sk_test_` style keys, JSON Web Tokens, and so on). |
| `secret-assignment` | A key named like `password`, `passwd`, `secret`, `client_secret`, `api_key`, `access_key`, `auth_token`, `access_token` or `token` (also inside names like `DB_PASSWORD`), followed by `= value` (6+ characters), `: "quoted value"` (6 to 256 characters), or `: value` of 8+ characters with a digit and a letter among its first 256 characters. Placeholders such as `<redacted>`, `***`, `redacted`, `none`, `null` and `changeme` are ignored, so prose like `Password: stored in the password manager` passes. |

Canonical notes are intentionally not privacy-scanned by the validator; to check them, run the privacy lint on the vault folder (see [privacy.md](privacy.md#privacy-lint)).
