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

What exists today: `tools/brain_validate.py` privacy-scans every intake note and every proposal file line by line (and again with `_emphasis_` underscores blanked, so Markdown emphasis cannot hide a match), plus the administrative Markdown and any non-empty `.gitkeep` in `intake/`, and the decoded strings of frontmatter values and proposal operations (so YAML and JSON escapes cannot hide a secret), with the patterns in its `PRIVACY_PATTERNS` table. Each hit is a `privacy-<name>` error. The patterns cover IPv4 and IPv6 addresses (including `::1`), MAC addresses, tailnet and internal hostnames (`.local`, `.lan`, `.internal`, `.intranet`, `.corp`, `.localdomain`, `home.arpa`), email addresses, credentials in URLs (also with an empty user), home folder paths that name an account (`/Users/...`, `/home/...`, `C:\Users\...`), Tailscale keys, HTTP Basic credentials, private key and PGP private key blocks, common token formats (GitHub, `sk-` style, `sk_live_`/`sk_test_` style, Google API keys, JWTs, AWS access key ids, Slack, bearer tokens), and secrets assigned to keys such as `password` or `api_key`. See [intake-spec.md](intake-spec.md#privacy-patterns) for the exact names.

Not covered today:

- Canonical notes (`projects/`, `people/` and the other note folders) are intentionally not scanned in slice 1. They are meant to be written only from scanned proposals, and humans may edit them directly.
- The patterns catch common formats, not every secret. Agent instructions and human review still matter.
- A standalone, repo-wide privacy lint is planned for slice 3 and does not exist yet.
