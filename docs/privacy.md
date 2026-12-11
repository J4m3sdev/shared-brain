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

A full privacy lint that scans intake and proposals for these patterns is planned for slice 3 and does not exist yet. Until then, these rules are enforced by agent instructions and human review.
