#!/usr/bin/env python3
"""Read one authorized slice of a Markdown vault. See docs/query.md."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import unicodedata
from datetime import date
from pathlib import Path

import brain_validate as bv

INDEX = "query-index.json"
POLICY = "access.json"
EXCLUDE = {"intake", "raw", "templates", "maintenance", "history", "output", "archive"}
PUBLIC = ("path", "title", "summary", "status", "verification_state", "evidence_as_of")
LIMIT = 8 * 1024 * 1024
PHONE = re.compile(r"(?<!\w)\+?(?:\d[ .()-]*){10,15}(?!\w)")
LINK = re.compile(r"@|://|\[\[|\]\]|\b[\w-]+\.[a-zA-Z]{2,}\b")


class Refusal(Exception):
    """Only fixed reason codes reach the caller."""


def ensure(condition, code="BLOCKED"):
    if not condition:
        raise Refusal(code)


def key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def safe(value: str) -> str:
    ensure(isinstance(value, str) and 0 < len(value) <= 512 and value.isprintable())
    norm = key(value)
    ensure(norm and not bv.private_name(value) and not bv.private_name(norm))
    ensure(not PHONE.search(norm) and not LINK.search(norm.removesuffix(".md")))
    return value


def canonical(path: str) -> str:
    safe(path)
    parts = path.split("/")
    ensure(len(parts) >= 2 and parts[0] in bv.CANONICAL_FOLDERS)
    ensure(path.endswith(".md") and "\\" not in path and ":" not in path)
    ensure(all(p and not p.startswith((".", "_")) and key(p) not in EXCLUDE for p in parts))
    return path


def private_file(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        ensure(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        ensure(info.st_uid == os.getuid() and not info.st_mode & 0o077)
        raw = stream.read(LIMIT + 1)
        ensure(len(raw) <= LIMIT)
        return raw


def context(vault, zone):
    # The trusted host selects a private directory, never a caller-supplied zone map.
    store = Path(os.environ.get("BRAIN_QUERY_HOME", ""))
    root = Path(vault).absolute()
    ensure(bv.DIR_FD_WALK and store.is_absolute() and store.resolve(strict=True) == store)
    ensure(root.resolve(strict=True) == root and not bv.vault_root_symlink(str(root)))
    ensure(not store.is_relative_to(root) and not root.is_relative_to(store))
    ensure(not any(os.path.lexists(p / ".git") for p in (store, *store.parents)))
    info = store.stat()
    ensure(info.st_uid == os.getuid() and not info.st_mode & 0o077)
    policy = private_file(store / POLICY)
    access = bv._strict_json_loads(policy.decode("utf-8"))
    ensure(isinstance(access, dict) and set(access) == {"vault", "zone", "paths"})
    ensure(re.fullmatch("[a-z][a-z0-9-]{0,47}", zone) and zone == access["zone"])
    ensure(str(root) == access["vault"])
    paths = access["paths"]
    ensure(isinstance(paths, list) and paths and len(paths) <= 10000)
    ensure(len({key(canonical(p)) for p in paths}) == len(paths))
    return store, root, paths, hashlib.sha256(policy).hexdigest()


def project(path, raw):
    data, _, _ = bv.parse_frontmatter(raw.decode("utf-8"))
    ensure(data and data.get("category") == path.split("/")[0])
    kind = key(safe(data.get("type")))
    ensure(kind not in ("redirect", "template", "index", "proposal", "intake", "draft"))
    ensure(data.get("title"))
    record = {"path": path}
    for field in PUBLIC[1:]:
        value = data.get(field)
        record[field] = safe(value) if value is not None else None
    aliases = data.get("aliases", [])
    ensure(isinstance(aliases, list) and len(aliases) <= 64)
    record["aliases"] = [safe(alias) for alias in aliases]
    if record["evidence_as_of"]:
        ensure(bv._is_calendar_date(record["evidence_as_of"]))
    return record


def build(root, paths, scope, cached=None):
    # Check every authorized source, including non-matches. A changed alias can
    # turn an apparently unique lookup into an ambiguous one.
    fingerprint = hashlib.sha256(scope.encode())
    rows = [] if cached is None else cached
    with bv.VaultRoot(str(root)) as vault:
        for path in paths:
            try:
                fd = bv._open_nofollow(path, vault)
            except FileNotFoundError as exc:
                raise Refusal("STALE") from exc
            except bv._NotRegular as exc:
                raise Refusal("BLOCKED") from exc
            with os.fdopen(fd, "rb") as stream:
                ensure(os.fstat(fd).st_nlink == 1)
                raw = stream.read(bv.MAX_FILE_BYTES + 1)
                ensure(len(raw) <= bv.MAX_FILE_BYTES)
            fingerprint.update(hashlib.sha256(raw).digest())
            if cached is None:
                rows.append(project(path, raw))
    fingerprint.update(json.dumps(rows, sort_keys=True).encode())
    return {"version": 1, "revision": fingerprint.hexdigest(), "records": rows}


def replace_index(store, data):
    encoded = json.dumps(data, sort_keys=True, ensure_ascii=False).encode()
    ensure(len(encoded) <= LIMIT)
    fd, name = tempfile.mkstemp(prefix=".query-", dir=store)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, store / INDEX)
    finally:
        Path(name).unlink(missing_ok=True)


def resolve(rows, query, max_age):
    needle = key(safe(query))
    ensure(not needle.startswith(("/", "~")) and "\\" not in needle)
    ensure(all(p and not p.startswith((".", "_")) for p in needle.split("/")))
    if "/" in needle:
        canonical(needle if needle.endswith(".md") else needle + ".md")
    ranked = {}
    for row in rows:
        path = row["path"]
        tiers = ([path, path[:-3]], [row["title"]], row["aliases"], [Path(path).stem])
        if "/" in needle:
            tiers = tiers[:1]
        for score, values in enumerate(tiers):
            if any(key(value) == needle for value in values):
                ranked.setdefault(score, []).append(row)
                break
    ensure(ranked, "NOT_FOUND")
    best = ranked[min(ranked)]
    ensure(len(best) == 1, "AMBIGUOUS")
    hit = best[0]
    as_of = hit["evidence_as_of"]
    age = (date.today() - date.fromisoformat(as_of)).days if as_of else None
    ensure(age is None or age >= 0, "STALE")
    if max_age is not None:
        ensure(age is not None and 0 <= age <= max_age, "STALE")
    return {"result": "FOUND", **{k: hit[k] for k in PUBLIC}}


def query(vault, zone, term=None, *, rebuild=False, max_age=None):
    try:
        ensure(max_age is None or (type(max_age) is int and max_age >= 0))
        store, root, paths, scope = context(vault, zone)
        if rebuild:
            data = build(root, paths, scope)
            replace_index(store, data)
            if term is None:
                return {"result": "INDEXED", "count": len(paths)}
        else:
            try:
                data = bv._strict_json_loads(private_file(store / INDEX).decode())
            except FileNotFoundError as exc:
                raise Refusal("STALE") from exc
            ensure(isinstance(data, dict) and data.get("version") == 1, "STALE")
            ensure(isinstance(data.get("records"), list), "STALE")
            current = build(root, paths, scope, cached=data["records"])
            ensure(data.get("revision") == current["revision"], "STALE")
        rows = data["records"]
        ensure(isinstance(rows, list) and len(rows) == len(paths))
        for row, path in zip(rows, paths, strict=True):
            ensure(row["path"] == path and isinstance(row["aliases"], list))
            for value in [row[k] for k in PUBLIC] + row["aliases"]:
                if value is not None:
                    safe(value)
        return resolve(rows, term, max_age)
    except Refusal as exc:
        return {"result": exc.args[0]}
    except (OSError, ValueError, KeyError, TypeError, RecursionError, AttributeError):
        return {"result": "BLOCKED"}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, '{"result":"BLOCKED"}\n')


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--vault", required=True)
    parser.add_argument("--zone", required=True)
    parser.add_argument("--rebuild", action="store_true")
    parser.add_argument("--max-age-days", type=int)
    parser.add_argument("term", nargs="?")
    args = parser.parse_args(argv)
    if not args.rebuild and not args.term:
        parser.error("a lookup term is required")
    reply = query(args.vault, args.zone, args.term, rebuild=args.rebuild,
                  max_age=args.max_age_days)
    print(json.dumps(reply, ensure_ascii=False, sort_keys=True))
    return 0 if reply["result"] in ("FOUND", "INDEXED") else 1


if __name__ == "__main__":
    sys.exit(main())
