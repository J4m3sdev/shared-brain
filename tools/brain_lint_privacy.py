#!/usr/bin/env python3
"""Privacy lint for the shared-brain repo: secrets, personal data and network identifiers.

It uses the validator's privacy engine (PRIVACY_PATTERNS through scan_privacy in
brain_validate.py), so the repo and the vault follow one set of rules. By default it
scans every git-tracked file in the working tree. --staged scans the staged blobs, for a
pre-commit hook. Explicit paths scan just those files or folders. Without git (or outside
a work tree) it walks the folder, skipping .git, caches and pr1-* folders.

Binary files (any NUL byte), files over 1 MiB, symlinks and anything that is not a
regular file are skipped, never followed. --fail-on-skip reports skips as findings.
A local deny-list (default
.brain-privacy-deny.local at the repo root, one term per line) adds literal terms that
must never be committed; it must be git-ignored, and a tracked deny-list refuses the run.
.brain-privacy-allow (tracked) allows an exact number of hits of one rule in one file,
for the few files that document the patterns on purpose.

Output names the file, line and rule only, never the matched text or a deny-list term.
Exit codes: 0 clean, 1 findings, 2 usage, setup or internal error. See docs/privacy.md.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field

import brain_validate as bv

DENY_FILE = ".brain-privacy-deny.local"
ALLOW_FILE = ".brain-privacy-allow"
MAX_BYTES = bv.MAX_FILE_BYTES
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".venv",
             "venv", "node_modules"}
SKIP_DIR_GLOBS = ("pr1-*",)
SKIP_FILE_GLOBS = ("*.py[cod]", ".DS_Store")
SKIP_KINDS = ("binary", "too-large", "symlink", "not-regular", "missing")
PRIVACY_RULES = {"privacy-" + p.name for p in bv.PRIVACY_PATTERNS}
_ALLOW_PATH_RE = re.compile(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*")


class Usage(Exception):
    pass


@dataclass
class Report:
    mode: str = ""
    scanned: int = 0
    skipped: Counter = field(default_factory=Counter)
    findings: list = field(default_factory=list)  # (path, line, rule)
    errors: list = field(default_factory=list)  # (path, line, rule): exit 2
    terms: list = field(default_factory=list)  # deny-list terms, for redacting paths

    @property
    def exit_code(self) -> int:
        return 2 if self.errors else 1 if self.findings else 0

    def shown(self, path: str) -> str:
        """A path for output; one that holds a deny-list term or matches a privacy
        pattern is shown only as (redacted:<first 8 hex of its sha256>)."""
        if path_hits(path, self.terms):
            return "(redacted:" + hashlib.sha256(path.encode("utf-8", "surrogateescape")
                                                 ).hexdigest()[:8] + ")"
        return bv.safe_text(path, None)

    def to_dict(self) -> dict:
        def rows(items):
            return [{"path": self.shown(p), "line": ln, "rule": r}
                    for p, ln, r in sorted(items)]
        return {"ok": self.exit_code == 0, "exit_code": self.exit_code, "mode": self.mode,
                "scanned": self.scanned,
                "skipped": {kind: self.skipped.get(kind, 0) for kind in SKIP_KINDS},
                "findings": rows(self.findings), "errors": rows(self.errors)}


# --------------------------------------------------------------------------
# Scanning
# --------------------------------------------------------------------------

def privacy_hits(text: str) -> list[tuple[int, str]]:
    """(line, "privacy-<name>") hits from the validator's scan_privacy. A line longer
    than the validator's limit (which the validator itself skips) is scanned in
    overlapping windows."""
    return [(ln, "privacy-" + name) for ln, name in bv.scan_privacy(text, windows=True)]


def deny_hits(text: str, terms: list[str]) -> list[tuple[int, str]]:
    if not terms:
        return []
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return [(ln, "deny-term") for ln, line in enumerate(text.split("\n"), 1)
            if any(term in line.casefold() for term in terms)]


def path_hits(path: str, terms: list[str]) -> list[str]:
    """Rules a file name itself breaks: privacy-<name> and deny-term."""
    rules = sorted({"privacy-" + name for name in bv.name_privacy_hits(path)})
    if any(term in path.casefold() for term in terms):
        rules.append("deny-term")
    return rules


def scan_bytes(data: bytes, terms: list[str]) -> list[tuple[int, str]] | None:
    """Hits for one file's bytes, or None for a binary file (any NUL byte)."""
    if b"\0" in data:
        return None
    text = data.decode("utf-8", errors="replace")
    return sorted(set(privacy_hits(text)) | set(deny_hits(text, terms)))


# --------------------------------------------------------------------------
# git
# --------------------------------------------------------------------------

def _git(root: str, args: list[str], stdin: bytes | None = None) -> bytes | None:
    """stdout of a git command run in root, or None when git is missing or fails."""
    try:
        done = subprocess.run(["git", *args], cwd=root, input=stdin, capture_output=True,
                              check=False)
    except (OSError, ValueError):
        return None
    return done.stdout if done.returncode == 0 else None


def git_toplevel(root: str) -> str | None:
    out = _git(root, ["rev-parse", "--show-toplevel"])
    if out is None or not out.strip():
        return None
    top = os.fsdecode(out.rstrip(b"\r\n"))
    return top if os.path.isdir(top) else None


def _split_z(out: bytes) -> list[str]:
    return [os.fsdecode(p) for p in out.split(b"\0") if p]


def _staged_file(root: str, rel: str) -> bytes | None:
    """The staged (index, stage 0) content of a regular file, or None when it is not in
    the index as a regular file."""
    index = _git(root, ["ls-files", "-s", "-z", "--", rel])
    if not index:
        return None
    meta = os.fsdecode(index.split(b"\0")[0]).partition("\t")[0].split()
    if len(meta) != 3 or not meta[0].startswith("100") or meta[2] != "0":
        return None
    return _git(root, ["cat-file", "blob", meta[1]])


def git_tracked(root: str) -> list[str]:
    out = _git(root, ["ls-files", "-z"])
    if out is None:
        raise Usage("git-failed")
    return _split_z(out)


def staged_blobs(root: str, report: Report):
    """Yield (path, data, problem) for each added, copied, modified or renamed staged
    file: problem is None, or "symlink", "not-regular" (a submodule) or "too-large" (a
    blob over MAX_BYTES, never read) for one whose content is skipped. Every name is
    yielded, so every staged file name is scanned."""
    names = _git(root, ["diff", "--cached", "--name-only", "-z", "--diff-filter=ACMRT"])
    index = _git(root, ["ls-files", "-s", "-z"])
    if names is None or index is None:
        raise Usage("git-failed")
    wanted = set(_split_z(names))
    entries = []
    for item in _split_z(index):
        meta, _, path = item.partition("\t")
        fields = meta.split()
        if path not in wanted or len(fields) != 3 or fields[2] != "0":
            continue
        wanted.remove(path)
        mode, sha = fields[0], fields[1]
        if mode == "120000":
            yield path, None, "symlink"
        elif not mode.startswith("100"):
            yield path, None, "not-regular"
        else:
            entries.append((path, sha))
    if wanted:  # The index changed or its listing was incomplete.
        raise Usage("git-failed")
    if not entries:
        return
    checked = _git(root, ["cat-file", "--batch-check"],
                   "".join(sha + "\n" for _, sha in entries).encode())
    if checked is None:
        raise Usage("git-failed")
    lines = checked.decode("ascii", errors="replace").splitlines()
    if len(lines) != len(entries):
        raise Usage("git-failed")
    small = []
    for (path, sha), line in zip(entries, lines, strict=True):
        parts = line.split()
        if len(parts) != 3 or parts[:2] != [sha, "blob"] or not parts[2].isdigit():
            raise Usage("git-failed")
        size = int(parts[2])
        if size > MAX_BYTES:
            yield path, None, "too-large"
        else:
            small.append((path, sha, size))
    if not small:
        return
    batch = "".join(sha + "\n" for _, sha, _ in small).encode("ascii")
    out = _git(root, ["cat-file", "--batch"], batch)
    if out is None:
        raise Usage("git-failed")
    pos = 0
    for path, sha, size in small:
        expected = f"{sha} blob {size}".encode("ascii")
        end = out.find(b"\n", pos)
        stop = end + 1 + size
        if end < 0 or out[pos:end] != expected or out[stop:stop + 1] != b"\n":
            raise Usage("git-failed")
        yield path, out[end + 1:stop], None
        pos = stop + 1
    if pos != len(out):
        raise Usage("git-failed")


# --------------------------------------------------------------------------
# Working-tree files
# --------------------------------------------------------------------------

def _skip_dir(name: str) -> bool:
    return name in SKIP_DIRS or any(fnmatch.fnmatch(name, g) for g in SKIP_DIR_GLOBS)


def _skip_file(name: str) -> bool:
    return any(fnmatch.fnmatch(name, g) for g in SKIP_FILE_GLOBS)


def walk(top: str, report: Report):
    """Yield the paths below top (relative to it, with "/"), skipping SKIP_DIRS and
    SKIP_DIR_GLOBS folders. A symlinked folder is yielded itself (so its name is scanned;
    reading it is then skipped as a symlink), never entered. A folder that cannot be
    listed is a walk-failed error (exit 2), never skipped quietly."""
    def failed(error: OSError) -> None:
        where = os.path.relpath(error.filename or top, top).replace(os.sep, "/")
        report.errors.append((where, 0, "walk-failed"))

    for dirpath, dirnames, filenames in os.walk(top, onerror=failed, followlinks=False):
        keep, links = [], []
        for name in sorted(dirnames):
            if _skip_dir(name):
                continue
            (links if os.path.islink(os.path.join(dirpath, name)) else keep).append(name)
        dirnames[:] = keep
        rel_dir = os.path.relpath(dirpath, top)
        for name in sorted(filenames + links):
            if not _skip_file(name):
                rel = name if rel_dir == "." else os.path.join(rel_dir, name)
                yield rel.replace(os.sep, "/")


def read_file(rel: str, root) -> tuple[bytes | None, str | None]:
    """(data, None), or (None, kind) for a skipped file, or (None, "unreadable")."""
    data, problem = bv._read_nofollow(rel, root)
    if problem is None:
        return data, None
    if problem in ("symlink", "not-regular", "too-large"):
        return None, problem
    if problem in ("FileNotFoundError", "NotADirectoryError"):
        return None, "missing"
    return None, "unreadable"


# --------------------------------------------------------------------------
# Deny-list and allow-list
# --------------------------------------------------------------------------

def _inside(path: str, root: str) -> str | None:
    """path relative to root with "/" separators, or None when it is outside root. The
    folder part is resolved (root is too) before any ".." in it is applied, as the
    system does (never abspath() first: alias/../x is below alias's target), so a path
    reached through a symlinked folder is still known to be inside; the last component
    is not, so a symlink is seen."""
    head, tail = os.path.split(path)
    if tail in ("", os.curdir, os.pardir):
        real = os.path.realpath(path)
    else:
        real = os.path.join(os.path.realpath(head or os.curdir), tail)
    rel = os.path.relpath(real, root)
    if rel == os.curdir or rel == os.pardir or rel.startswith(os.pardir + os.sep):
        return None
    return rel.replace(os.sep, "/")


def load_deny(path: str, explicit: bool, root: str, tracked: list[str] | None,
              report: Report) -> list[str]:
    """Case-folded deny-list terms. A tracked deny-list (or, inside a git work tree, one
    that is not git-ignored) refuses the run; its terms are never printed."""
    shown = path if explicit else DENY_FILE
    rel = _inside(path, root)
    if tracked is not None and rel is not None:
        if rel.casefold() in {t.casefold() for t in tracked}:
            report.errors.append((shown, 0, "deny-file-tracked"))
            return []
    if not os.path.lexists(path):
        if explicit:
            report.errors.append((shown, 0, "deny-file-missing"))
        return []
    if tracked is not None and rel is not None:
        ignored = _git(root, ["check-ignore", "-q", "--", rel])
        if ignored is None:
            report.errors.append((shown, 0, "deny-file-not-ignored"))
            return []
    data, problem = bv._read_nofollow(path)
    try:
        text = data.decode("utf-8") if problem is None else None
    except UnicodeDecodeError:
        text = None
    if text is None:
        report.errors.append((shown, 0, "deny-file-invalid"))
        return []
    terms = []
    for line in text.splitlines():
        term = line.strip()
        if term and not term.startswith("#"):
            terms.append(term.casefold())
    return terms


def load_allow(root, report: Report, staged: bool = False
               ) -> dict[tuple[str, str], tuple[int, int]]:
    """{(path, rule): (count, line)} from ALLOW_FILE: the working-tree copy, or with
    staged the copy in the index (so an unstaged edit cannot allow a staged hit). Each
    entry is `<path> <privacy-rule> <count>  # reason`; a reason is required."""
    if staged:
        data, problem = _staged_file(root.path, ALLOW_FILE), None
        if data is None:
            return {}
    else:
        data, problem = bv._read_nofollow(ALLOW_FILE, root)
    if problem in ("FileNotFoundError", "NotADirectoryError"):
        return {}
    try:
        text = data.decode("utf-8") if problem is None else None
    except UnicodeDecodeError:
        text = None
    if text is None:
        report.errors.append((ALLOW_FILE, 0, "allow-file-invalid"))
        return {}
    allow = {}
    for ln, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        entry, _, reason = line.partition("#")
        fields = entry.split()
        if (not reason.strip() or len(fields) != 3 or not _ALLOW_PATH_RE.fullmatch(fields[0])
                or ".." in fields[0].split("/") or fields[1] not in PRIVACY_RULES
                or not fields[2].isdigit() or int(fields[2]) < 1
                or (fields[0], fields[1]) in allow):
            report.errors.append((ALLOW_FILE, ln, "allow-file-invalid"))
            continue
        allow[(fields[0], fields[1])] = (int(fields[2]), ln)
    return allow


def apply_allow(results: dict, allow: dict, full: bool, report: Report) -> None:
    """Drop allowed hits. An entry whose count does not match exactly allows nothing and
    adds an allow-count finding; in a full scan, so does one whose file was not scanned."""
    for path, hits in results.items():
        counts = Counter(rule for _, rule in hits)
        for ln, rule in hits:
            entry = allow.get((path, rule))
            if entry is None or entry[0] != counts[rule]:
                report.findings.append((path, ln, rule))
    for (path, rule), (count, ln) in allow.items():
        if path in results:
            if sum(1 for _, r in results[path] if r == rule) != count:
                report.findings.append((ALLOW_FILE, ln, "allow-count"))
        elif full:
            report.findings.append((ALLOW_FILE, ln, "allow-count"))


# --------------------------------------------------------------------------
# Run
# --------------------------------------------------------------------------

def lint(args) -> Report:
    report = Report()
    if not os.path.isdir(args.root):
        raise Usage("root-missing")
    root = os.path.realpath(args.root)
    top = git_toplevel(root)
    if top is not None:
        root = os.path.realpath(top)
    if args.staged and top is None:
        raise Usage("git-unavailable")
    tracked = git_tracked(root) if top is not None else None
    explicit = args.deny_file is not None
    deny_path = args.deny_file if explicit else os.path.join(root, DENY_FILE)
    deny_real = os.path.realpath(deny_path)
    terms = load_deny(deny_path, explicit, root, tracked, report)
    report.terms = terms
    with bv.VaultRoot(root) as vroot:
        allow = load_allow(vroot, report, staged=args.staged)
        if report.errors:
            return report
        results: dict[str, list] = {}

        def scan(path: str, data: bytes | None, problem: str | None) -> None:
            report.findings.extend((path, 0, rule) for rule in path_hits(path, terms))
            if problem == "unreadable":
                report.findings.append((path, 0, "unreadable"))
                return
            hits = scan_bytes(data, terms) if problem is None else None
            if hits is None:
                reason = problem or "binary"
                report.skipped[reason] += 1
                if args.fail_on_skip:
                    report.findings.append((path, 0, "skipped-" + reason))
                return
            report.scanned += 1
            results[path] = hits

        if args.staged:
            report.mode = "staged"
            for path, data, problem in staged_blobs(root, report):
                scan(path, data, problem)
        elif args.paths:
            report.mode = "paths"
            for given in args.paths:
                for path, data, problem in _explicit(given, root, vroot, deny_real, report):
                    scan(path, data, problem)
        else:
            report.mode = "tracked" if tracked is not None else "walk"
            for rel in (tracked if tracked is not None else walk(root, report)):
                if _is_deny_list(os.path.join(root, rel), deny_real):
                    continue
                scan(rel, *read_file(rel, vroot))
        apply_allow(results, allow, report.mode in ("tracked", "walk"), report)
    return report


def _is_deny_list(path: str, deny_real: str) -> bool:
    """path is the deny-list file itself (never scanned). A symlink is never it: its
    name is scanned like any other, wherever it points."""
    return not os.path.islink(path) and os.path.realpath(path) == deny_real


def _no_trailing(given: str) -> str:
    """given without trailing separators or '/.' parts, so a symlink named with them is
    still seen as the symlink (lstat of 'link/' follows it). '/' stays '/'."""
    seps = "/" + os.sep
    name = given
    while True:
        trimmed = name.rstrip(seps)
        if trimmed[-2:-1] in tuple(seps) and trimmed.endswith("."):
            trimmed = trimmed[:-1]
        if not trimmed or trimmed == name:
            return name
        name = trimmed


def _explicit(given: str, root: str, vroot, deny_real: str, report: Report):
    """Yield (shown path, data, problem) for one path argument: a file, or every file
    below a folder. Paths inside the repo are read root-relative without following
    any symlink and shown repo-relative, so allow-list entries apply to them."""
    given = _no_trailing(given)  # 'link/' and 'link/.' would name the link's target
    if not os.path.lexists(given):
        raise Usage("path-missing")
    if os.path.islink(given):  # never followed, but its name is scanned
        rel = _inside(given, root)
        yield (given if rel is None else rel), None, "symlink"
        return
    if os.path.isdir(given):
        files = [os.path.join(given, rel) for rel in walk(given, report)]
    else:
        files = [given]
    for path in files:
        if _is_deny_list(path, deny_real):
            continue
        rel = _inside(path, root)
        if rel is not None:
            yield (rel, *read_file(rel, vroot))
        else:
            yield (path, *read_file(path, None))


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

USAGE_MESSAGES = {
    "root-missing": "--root is not a folder",
    "git-unavailable": "--staged needs git and a git work tree",
    "git-failed": "a git command failed",
    "path-missing": "a path argument does not exist",
}


class Parser(argparse.ArgumentParser):
    """argparse that never repeats a value: errors name only known option names."""

    def error(self, message: str):
        known = {s for action in self._actions for s in action.option_strings}
        names = sorted({n for n in re.findall(r"--[a-z][a-z-]*", message) if n in known})
        detail = f" ({', '.join(names)})" if names else ""
        bv._emit(f"brain_lint_privacy: invalid or missing option{detail}; see --help",
                 sys.stderr)
        raise SystemExit(2)


def build_parser() -> argparse.ArgumentParser:
    parser = Parser(prog="brain_lint_privacy.py",
                    description="Privacy lint: scan the repo with the validator's patterns.")
    parser.add_argument("paths", nargs="*", help="files or folders to scan instead")
    parser.add_argument("--staged", action="store_true",
                        help="scan staged blobs (for a pre-commit hook)")
    parser.add_argument("--fail-on-skip", action="store_true",
                        help="report each skipped file as a finding (exit 1)")
    parser.add_argument("--root", default=".", help="repo folder (default: .)")
    parser.add_argument("--deny-file", metavar="PATH",
                        help=f"local deny-list (default: {DENY_FILE} at the repo root)")
    parser.add_argument("--json", action="store_true", help="print one JSON document")
    return parser


def main(argv=None) -> int:
    """Run the CLI. Never raises and never prints a traceback."""
    try:
        return _main(argv)
    except KeyboardInterrupt:
        return 130
    except Exception as e:  # noqa: BLE001 - report, never traceback
        try:
            bv._emit(f"brain_lint_privacy: internal error ({type(e).__name__})", sys.stderr)
        except Exception:  # noqa: BLE001 - stderr itself is unusable
            pass
        return 2


def _main(argv) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2
    if args.staged and args.paths:
        bv._emit("brain_lint_privacy: --staged takes no path arguments", sys.stderr)
        return 2
    try:
        report = lint(args)
    except Usage as e:
        bv._emit(f"brain_lint_privacy: {USAGE_MESSAGES[str(e)]} ({e})", sys.stderr)
        return 2
    if args.json:
        bv._emit(json.dumps(report.to_dict(), sort_keys=True), sys.stdout)
    else:
        for path, ln, rule in sorted(report.findings):
            bv._emit(f"{report.shown(path)}:{ln}: [{rule}]", sys.stdout)
        for path, ln, rule in sorted(report.errors):
            bv._emit(f"{report.shown(path)}:{ln}: [{rule}]", sys.stderr)
    skipped = sum(report.skipped.values())
    if report.errors and not report.scanned:
        summary = "refused, nothing scanned"
    elif report.errors:
        summary = (f"{len(report.findings)} finding(s) and {len(report.errors)} error(s);"
                   f" scanned {report.scanned} file(s) ({report.mode}), skipped {skipped}")
    else:
        summary = (f"{len(report.findings)} finding(s); scanned {report.scanned} file(s)"
                   f" ({report.mode}), skipped {skipped}")
    bv._emit(f"brain_lint_privacy: {summary}", sys.stderr)
    return report.exit_code


if __name__ == "__main__":
    sys.exit(main())
