# Query an existing vault

Use the opt-in structure check first.

```sh
python3 tools/brain_validate.py "$VAULT" --profile existing-vault --format json
python3 tools/brain_lint_privacy.py --root "$VAULT" "$VAULT" --json
```

The profile checks note metadata and Markdown navigation. It skips inbox schemas,
proposal compatibility and publisher configuration. It tries vault paths, relative
paths and unique filenames. It normalizes Unicode and reports case differences,
ambiguous targets and excluded references separately. It checks file targets only.
Use the actual file path for a wiki link and put any display label after the pipe.
Links into excluded directories such as `_meta/` produce an `excluded-link` warning
even when a target is absent. Generated top-level indexes remain navigable by
qualified path. The default validator still enforces the original publishing contract. Both profiles
promote warnings to errors under `--strict`.

Privacy is a separate check. Passing an explicit path includes eligible untracked
files. Review the skipped counts and protect diagnostics as private data. The
patterns cannot certify that a vault contains no sensitive data.

## Establish a trusted scope

The launcher fixes a private `BRAIN_QUERY_HOME` per reader and zone, outside the
vault, version control and synced folders. Use an absolute physical path with mode
0700. Put an owner-only `access.json` (0600) there. Example policy for a fictional
studio, with the vault path replaced at provisioning time:

```json
{
  "vault": "/data/acme",
  "zone": "studio",
  "paths": ["projects/alpha.md", "decisions/launch.md"]
}
```

Grant individual files after review. There is no implicit access to the rest of
a folder. The host must control the policy, environment, files and process.
Pass only the lookup text from the bot. A user who can run arbitrary code as the
same OS account could read the source files directly. Isolate untrusted readers
with OS permissions or a trusted service. Keep different scopes in separate stores.

Only Markdown in the eight canonical categories is eligible. Both tools exclude
hidden and underscore directories, intake, raw, templates, drafts, output, archive,
maintenance and history at any depth, with the navigation exception above.
Symlinks and multiply linked files are refused. Use a POSIX host with descriptor
relative access. Unsupported hosts fail closed. Files need a category matching the
top-level folder, a type and a title. Optional aliases use a YAML list, for example
`aliases: ["Studio Alpha"]`. Keep the optional summary short, public within its zone
and free of addresses, credentials and embedded links. Every projected field and
path is screened before writing. Invalid or flagged input blocks the whole rebuild.
Titles, aliases, filenames and lookup terms can use bare dotted product or domain
names. URL schemes, explicit links, contact details and private addresses are still
screened. Use plain prose without domain names in summaries.

## Prepare a note for lookup

The canonical note templates start with `aliases: []`, `summary: null` and
`evidence_as_of: null`. Leave unknown values unset. When the curator has a dated
source, include the reviewed fields in the proposal for the note. For example,
the frontmatter for `projects/alpha.md` could look like this.

```yaml
---
title: Acme launch
date: 2026-01-05
type: project
category: projects
aliases: ["Studio Alpha"]
summary: "The staging site is waiting for a contact form check."
evidence_as_of: 2026-01-15
status: active
verification_state: verified_direct
---
```

Use the date of the evidence supporting the summary. Never substitute the note's
creation or edit date. Keep the source in the note itself. Existing notes without
these fields still work for basic lookups. With `--max-age-days`, a missing or old
evidence date returns `STALE` even immediately after a rebuild.

## Rebuild and look up

```sh
export BRAIN_QUERY_HOME=/private/acme-reader
python3 tools/brain_query.py --vault "$VAULT" --zone studio --rebuild
python3 tools/brain_query.py --vault "$VAULT" --zone studio -- "Studio Alpha"
python3 tools/brain_query.py --vault "$VAULT" --zone studio --max-age-days 14 -- "Studio Alpha"
```

The launcher can request a rebuild after a successful publication. This is a
separate local command. No publisher or daemon is changed. Rebuild creates a
private temporary file and atomically replaces the JSON index. It does not write
to the vault. A failed rebuild leaves the prior index in place.

### Diagnose a blocked rebuild locally

```sh
python3 tools/brain_query.py --vault "$VAULT" --zone studio --rebuild --diagnose
```

This is a real rebuild. Use this option only in an operator-controlled terminal.
On a blocked rebuild, stdout remains the normal failure result. Stderr gets one
JSON object with only the first blocking note’s authorized relative `path` and
a fixed `reason_code`, such as `INVALID_FRONTMATTER`, `INVALID_DATE`, `LINK` or
`PRIVATE_METADATA`. A failure before a safe path is available uses a null path.
No field values, note excerpts or exception messages are included. Keep paths
local and never forward stderr to a bot. Diagnostics cannot accompany a search
term. Without the flag no diagnostic is emitted.

### Lookup behavior

An exact path wins, then title, alias and unique stem. Matching folds case and
normalizes Unicode and whitespace. A path query only matches an authorized path.
Each lookup checks the policy, cached records and the bytes of every granted note
to catch changed names and stale results. Cost grows with the total granted bytes.
Keep the list small. The digest detects accidental drift and provides no protection
against a malicious index owner.

The JSON result is one of the following.

- `INDEXED` or `FOUND` (exit 0). A hit returns the canonical path, title, summary,
  status, verification state and evidence date. Missing fields stay null. The
  note body and alias list are never returned. A match does not verify the facts.
- `AMBIGUOUS` or `NOT_FOUND` (exit 1). Refine the term or use the exact authorized
  path. Missing and out-of-scope names are indistinguishable.
- `STALE` (exit 1). Rebuild an absent or changed index. Future evidence is stale.
  With a maximum age, unknown or old evidence also fails. Refresh from a dated
  source. A file edit date never substitutes for evidence.
- `BLOCKED` (exit 1, or 2 for usage errors). Check permissions, policy, approved
  paths, metadata and privacy locally. Never widen access automatically.
