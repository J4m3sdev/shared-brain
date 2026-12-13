#!/usr/bin/env python3
"""Apply curator proposals to a shared-brain vault: the only writer of canonical notes.

Every rule about what a proposal may do comes from brain_validate.py (parsing, path
rules, reserved and instruction files, the config policy, privacy, provenance and target
hashes). This tool adds the decisions and the writing: which proposals apply now, which
wait for a human, and a transaction per proposal that is audited by the validator and
rolled back if the vault would get any new finding (or any finding at all on the
proposal, its sources, its targets or the touched indexes).

The vault root is opened once without following symlinks and every read and write goes
through descriptors opened from it with O_NOFOLLOW. Each file is staged in a temporary
file in its own folder, synced, recorded in the transaction's journal, and moved into
place (link() for a new file, so nothing is ever replaced by a create; rename() for an
edit), with the target and the folder re-checked right before and after. One exclusive
lock on _meta/ is held for the whole run; a dry run writes nothing and takes no lock.
The audits are cached per file (AuditCache), so a proposal re-validates only what it
touched and what depends on it. See docs/publisher.md.

Exit codes: 0 everything applied, held or skipped, a reconcile or reject recorded (or
nothing to do); 1 at least one proposal was stale_hash, invalid, audit_failed or
apply_failed; 2 usage, config, lock, ledger, receipts, rollback or internal error; 130
interrupted. Messages name only rule ids, proposal files (a name matching a privacy
pattern is shown as (redacted)) and operation indexes, never file contents, target text
or hashes.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import math
import os
import posixpath
import re
import secrets
import stat
import sys
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone

import brain_validate as bv

try:
    import fcntl
except ImportError:  # Windows: the publisher refuses to run (see docs/publisher.md)
    fcntl = None

STATUSES = ("applied", "held", "stale_hash", "invalid", "skipped_duplicate", "audit_failed",
            "apply_failed", "rejected")
FAILED = ("stale_hash", "invalid", "audit_failed", "apply_failed")
META = "_meta"
LEDGER = "_meta/publish-ledger.jsonl"
HOLDS = "_meta/publish-holds.jsonl"  # a second, independent copy of the hold memory
RECEIPTS = "intake/RECEIPTS.md"
PROPOSALS = "intake/proposals"
CURRENT_STATE = "current state.md"
TMP_PREFIX = ".tmp-publish-"
MAX_LEDGER_BYTES = 64 * 1024 * 1024
LOCK_TIMEOUT_ENV = "BRAIN_PUBLISH_LOCK_TIMEOUT"
LOCK_TIMEOUT = 10.0
EXIT_INTERRUPTED = 130
# The schema's proposal_id shape, up to the longest one a proposal file name can hold.
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,254}")
REDACTED = bv.REDACTED
RECEIPTS_MAX_BYTES = 1024 * 1024 - 64 * 1024  # stays below the validator's 1 MiB limit
RECEIPT_NOTE_CHARS = 2000  # a longer note column is cut (the ledger keeps every rule)
OP_INDEX_RE = re.compile(r"operations\[([0-9]+)\]")
# Validator findings that mean the vault moved on since the curator hashed it.
STALE_RULES = frozenset({"source-hash-mismatch", "expected-hash-mismatch", "create-exists",
                         "target-missing"})
# Hold reasons come in two kinds. A human's --approve clears only REVIEWABLE holds (the
# approval rules, and the memory of an earlier hold). An INTEGRITY hold means the ledger
# and the proposal files disagree about what was already applied: approving would risk
# applying a change twice, so only --reconcile clears it. A rule in neither set is treated
# as an integrity hold (fail closed).
REVIEWABLE_HOLDS = frozenset({
    "hold-mode", "hold-op", "hold-contradiction", "hold-unverified-claim",
    "hold-verification", "hold-current-state", "hold-status-change", "awaiting-approval",
    "hold-after-hold", "hold-overlaps-held", "hold-rejected-by-human"})
INTEGRITY_HOLDS = frozenset({"hold-unrecorded-applied"})
assert not REVIEWABLE_HOLDS & INTEGRITY_HOLDS
# Rules of the receipts --reconcile writes (see Publisher.reconcile).
RECONCILE_BOUND = "reconciled-bound"
RECONCILE_SUPERSEDED = "reconciled-superseded"
# The rule of the receipt --reject writes (status rejected; see Publisher.reject).
REJECTED_BY_HUMAN = "rejected-by-human"
# Findings another pending or held proposal gets when an apply changes its target; it is
# stale now and gets its own stale_hash receipt when processed, so the audit allows them.
LIVE_TARGET_RULES = frozenset({"expected-hash-mismatch", "create-exists", "target-missing"})
WRITE_FLAGS = (os.O_RDWR | os.O_CREAT | os.O_EXCL | bv._flag("O_NOFOLLOW")
               | bv._flag("O_CLOEXEC"))
LEDGER_FLAGS = (os.O_WRONLY | os.O_APPEND | os.O_CREAT | bv._flag("O_NOFOLLOW")
                | bv._flag("O_CLOEXEC"))
_NO_DIR_SYNC = {errno.EINVAL, errno.ENOSYS, getattr(errno, "ENOTSUP", -1),
                getattr(errno, "EOPNOTSUPP", -1)}
RECEIPTS_HEADER = """---
title: Intake receipts
type: receipts
generated: true
---

# Intake receipts

Generated by the publisher. Do not edit by hand. One row per intake event.

Statuses: `applied`, `held`, `stale_hash`, `invalid`, `skipped_duplicate`, `audit_failed`, \
`apply_failed`, `rejected`. A `rejected` row with `rejected-by-human` is a human's \
decision against that change: its events are not proposed again (a proposal citing one \
is held, `hold-rejected-by-human`, until a human approves it).

## Events

| event_id | intake_path | source_sha256 | status | proposal_id | updated_at | note |
| --- | --- | --- | --- | --- | --- | --- |
"""


class UsageError(Exception):
    pass


class Fatal(Exception):
    """Refuse the whole run (config, lock, ledger, platform): exit 2, nothing written."""

    def __init__(self, findings: list[bv.Finding]):
        super().__init__("fatal")
        self.findings = findings


class Outcome(Exception):
    """Ends one proposal with a status and (rule, op index or None) reasons."""

    def __init__(self, status: str, rules: list[tuple[str, int | None]]):
        super().__init__(status)
        self.status = status
        self.rules = rules


class RollbackFailed(Exception):
    """A rollback left files it could not restore: problems is [(path, rule)]."""

    def __init__(self, problems: list[tuple[str, str]]):
        super().__init__("rollback")
        self.problems = problems


@dataclass
class Result:
    path: str
    status: str
    proposal_id: str | None = None
    ops: int = 0
    rules: list[tuple[str, int | None]] = field(default_factory=list)
    approved_by: str | None = None
    events: list[dict] = field(default_factory=list)
    sha: str | None = None  # sha256 of the proposal bytes as loaded
    final_sha: str | None = None  # after status: applied
    record: bool = True  # False: reported only (a status: applied file), never recorded
    targets: list[str] = field(default_factory=list)  # _target_refs of the operations
    held_sha: str | None = None  # the sha of the held version this outcome resolves

    def to_dict(self) -> dict:
        out = {"path": _shown(self.path), "status": self.status,
               "proposal_id": self.proposal_id, "ops": self.ops,
               "findings": [{"rule": rule, "op": op} for rule, op in self.rules]}
        if self.approved_by is not None:
            out["approved_by"] = self.approved_by
        return out

    def receipt(self) -> dict:
        path = _recordable_path(self.path)
        entry = {"ts": _now(), "proposal_id": self.proposal_id, "proposal_path": path,
                 "proposal_sha256": self.final_sha or self.sha, "status": self.status,
                 "ops": self.ops, "rules": [rule for rule, _ in self.rules],
                 "events": self.events}
        if path is None:
            entry["proposal_ref"] = _path_ref(self.path)
        if self.approved_by is not None:
            entry["approved_by"] = self.approved_by
        if self.status == "held" and self.targets:
            entry["target_refs"] = list(self.targets)
        if self.held_sha is not None:
            entry["held_sha256"] = self.held_sha
        return entry


def _finding(rule: str, message: str, path: str = ".") -> bv.Finding:
    return bv.Finding(path, 1, rule, message)


def _errno_name(e: OSError) -> str:
    return errno.errorcode.get(e.errno or 0, type(e).__name__)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Every value that reaches the output, the ledger, intake/RECEIPTS.md or an index goes
# through bv.private_name (whole value, after each separator, length capped): _slug,
# _shown, _recordable_path, recorded_events, _cell and render_index.

def _slug(value) -> str | None:
    """value when it is a plain slug without a privacy hit, else None (never recorded)."""
    if isinstance(value, str) and SLUG_RE.fullmatch(value) and not bv.private_name(value):
        return value
    return None


def _shown(path: str) -> str:
    """A path for output: control characters escaped, and REDACTED when any privacy
    pattern matches it (a file name is never echoed with a private value in it)."""
    return REDACTED if bv.private_name(path) else bv.safe_text(path)


def _recordable_path(path: str) -> str | None:
    """The proposal path as the ledger may hold it, or None: one plain file name in
    intake/proposals/ without control characters or a privacy hit."""
    if (_PROPOSAL_PATH_RE.fullmatch(path) and bv.safe_text(path, None) == path
            and not bv.private_name(path)):
        return path
    return None


def _path_ref(path: str) -> str:
    """sha256 of a proposal path: recorded (proposal_ref) in place of a path that is
    recorded as null, so the record still names its file without showing the name."""
    return _sha256(os.fsencode(path))


def _file_key(path: str) -> str:
    """How a ledger record names the proposal file at path: its recordable path, else
    its proposal_ref (a path is never 64 hex digits, so the two cannot meet)."""
    shown = _recordable_path(path)
    return shown if shown is not None else _path_ref(path)


def _record_key(record: dict) -> str | None:
    """The _file_key a ledger record names (None: an old record with neither)."""
    return record["proposal_path"] or record.get("proposal_ref")


def _cell(value) -> str:
    """One receipts table cell: REDACTED for anything private (bv.private_name, which
    also refuses a non-string or an over-long value), with control characters and '|'
    escaped so a value can never add a column or a line."""
    if value is None:
        return ""
    if bv.private_name(value):
        return REDACTED
    return bv.safe_text(value, None).replace("|", "\\|")


def _ident(st: os.stat_result) -> tuple[int, int]:
    return st.st_dev, st.st_ino


def _ident_at(dir_fd: int, name: str) -> tuple[int, int] | None:
    try:
        return _ident(os.stat(name, dir_fd=dir_fd, follow_symlinks=False))
    except OSError:
        return None


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _read_all(fd: int, limit: int) -> bytes | None:
    """Every byte from offset 0 (pread, so the descriptor's offset does not matter), or
    None when there are more than limit."""
    chunks, total = [], 0
    while total <= limit:
        chunk = os.pread(fd, min(1 << 20, limit + 1 - total), total)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return None if total > limit else b"".join(chunks)


# --------------------------------------------------------------------------
# File access below the pinned root (all through directory descriptors)
# --------------------------------------------------------------------------

def _open_dirs(root: bv.VaultRoot, parts: list[str], created: list | None = None) -> int:
    """Descriptor of the folder at parts below root, each step opened with O_NOFOLLOW.
    With created, missing folders are made: right before each mkdir() the folder it is
    made in must still be the one reached from the root (_reachable), and the parent's
    descriptor is duplicated before it, so nothing after the mkdir() can fail before
    (path, None, that dup) is appended to created; the lstat identity replaces None
    right after. A rollback then removes the very folder it made, even when opening it
    fails, and reports one whose identity could not be read (rollback-conflict). The
    opened folder must be that folder and still be reached from the root; else
    Outcome(apply_failed, target-moved)."""
    fd = os.dup(root.fd)
    try:
        for i, part in enumerate(parts):
            try:
                nxt = os.open(part, bv._DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                if created is None:
                    raise
                if not _reachable(root, parts[:i], fd):
                    raise Outcome("apply_failed", [("target-moved", None)]) from None
                parent = os.dup(fd)
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                except BaseException:
                    os.close(parent)
                    raise
                created.append(("/".join(parts[:i + 1]), None, parent))
                made = _ident(os.stat(part, dir_fd=fd, follow_symlinks=False))
                created[-1] = (created[-1][0], made, parent)
                nxt = os.open(part, bv._DIR_FLAGS, dir_fd=fd)
                if (_ident(os.fstat(nxt)) != made
                        or not _reachable(root, parts[:i + 1], nxt)):
                    os.close(nxt)
                    raise Outcome("apply_failed", [("target-moved", None)]) from None
            os.close(fd)
            fd = nxt
    except BaseException:
        os.close(fd)
        raise
    return fd


def _reachable(root: bv.VaultRoot, parts: list[str], fd: int) -> bool:
    """The folder at parts, opened again from the pinned root one O_NOFOLLOW step at a
    time, is the folder fd holds (st_dev, st_ino)."""
    try:
        fresh = _open_dirs(root, parts)
    except OSError:
        return False
    try:
        return _ident(os.fstat(fresh)) == _ident(os.fstat(fd))
    finally:
        os.close(fresh)


def _sync_dir(fd: int) -> None:
    try:
        os.fsync(fd)
    except OSError as e:
        if e.errno not in _NO_DIR_SYNC:
            raise


def _unlink_own(dir_fd: int, name: str, ident: tuple[int, int] | None) -> bool:
    """Remove name only while it is (not through a symlink) the file identified by
    ident. True when it is gone or was removed, False when something else is there or
    the removal failed."""
    try:
        now = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if ident is None or _ident(now) != ident:
        return False
    try:
        os.unlink(name, dir_fd=dir_fd)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def _read_at(dir_fd: int | None, name: str) -> tuple[bytes | None, int | None, tuple | None]:
    """(bytes, permission bits, (st_dev, st_ino)) of the regular file name in dir_fd, or
    (None, None, None) when it (or its folder: dir_fd None) does not exist. Raises
    Outcome(apply_failed) for a symlink, anything but a regular file, a file with more
    than one hard link (a write could reach a file outside the vault), one larger than
    1 MiB, or one that cannot be read."""
    if dir_fd is None:
        return None, None, None
    try:
        fd = os.open(name, bv._READ_FLAGS, dir_fd=dir_fd)
    except FileNotFoundError:
        return None, None, None
    except OSError as e:
        rule = "symlink" if e.errno in (errno.ELOOP, errno.EMLINK) else "file-error"
        raise Outcome("apply_failed", [(rule, None)]) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Outcome("apply_failed", [("target-not-file", None)])
        if st.st_nlink != 1:
            raise Outcome("apply_failed", [("hard-link", None)])
        data = _read_all(fd, bv.MAX_FILE_BYTES)
    except OSError:
        raise Outcome("apply_failed", [("file-error", None)]) from None
    finally:
        os.close(fd)
    if data is None:
        raise Outcome("apply_failed", [("file-too-large", None)])
    return data, stat.S_IMODE(st.st_mode), _ident(st)


class Dirs:
    """Folder descriptors below the pinned root for one transaction, each opened once
    through O_NOFOLLOW steps and held until close(). verify() walks the path again from
    the root and checks it still names the same folder, so a folder moved aside (and a
    copy put in its place) is noticed instead of written into unseen."""

    def __init__(self, root: bv.VaultRoot):
        self.root = root
        self.fds: dict[tuple[str, ...], int] = {}
        # path, ident (None until read), parent fd
        self.created: list[tuple[str, tuple[int, int] | None, int]] = []

    def get(self, parts: tuple[str, ...], create: bool = False) -> int | None:
        """The folder's descriptor; None when it does not exist (and create is False)."""
        if parts not in self.fds:
            try:
                self.fds[parts] = _open_dirs(self.root, list(parts),
                                             self.created if create else None)
            except FileNotFoundError:
                return None
            except OSError as e:
                rule = "symlink" if e.errno in (errno.ELOOP, errno.EMLINK,
                                                errno.ENOTDIR) else "file-error"
                raise Outcome("apply_failed", [(rule, None)]) from None
        return self.fds[parts]

    def verify(self, parts: tuple[str, ...]) -> None:
        """The folder at parts, opened again from the pinned root one O_NOFOLLOW step at
        a time, must be the folder this transaction holds (st_dev, st_ino); else
        Outcome(apply_failed, target-moved)."""
        if parts not in self.fds and self.get(parts) is None:
            raise Outcome("apply_failed", [("target-moved", None)])
        if not _reachable(self.root, list(parts), self.fds[parts]):
            raise Outcome("apply_failed", [("target-moved", None)])

    def close(self) -> None:
        for fd in self.fds.values():
            os.close(fd)
        self.fds.clear()
        for _, _, parent in self.created:
            os.close(parent)
        self.created.clear()


def _split(rel: str) -> tuple[tuple[str, ...], str]:
    parts = rel.split("/")
    return tuple(parts[:-1]), parts[-1]


def _staged_intact(dir_fd: int, tmp: str, fd: int, ident: tuple, data: bytes) -> bool:
    """The temporary name still is the staged file (not through a symlink) and the file
    still holds exactly data."""
    try:
        now = os.stat(tmp, dir_fd=dir_fd, follow_symlinks=False)
        return _ident(now) == ident and _read_all(fd, len(data)) == data
    except OSError:
        return False


def _restore_over(dir_fd: int, name: str, data: bytes, mode: int | None,
                  expect: tuple) -> bool:
    """Put data back at name, replacing what is there only while it still is the object
    identified by expect (what this run's rename put there). The bytes are staged and
    renamed into place like any write. True when name then holds them."""
    tmp = TMP_PREFIX + secrets.token_hex(8)
    ident = None
    try:
        fd = os.open(tmp, WRITE_FLAGS, 0o600, dir_fd=dir_fd)
    except OSError:
        return False
    try:
        ident = _ident(os.fstat(fd))
        _write_all(fd, data)
        os.fchmod(fd, 0o644 if mode is None else mode)
        os.fsync(fd)
        if (_ident(os.stat(name, dir_fd=dir_fd, follow_symlinks=False)) != expect
                or not _staged_intact(dir_fd, tmp, fd, ident, data)):
            return False
        os.rename(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        return _ident(os.stat(name, dir_fd=dir_fd, follow_symlinks=False)) == ident
    except OSError:
        return False
    finally:
        os.close(fd)
        _unlink_own(dir_fd, tmp, ident)


def _install(dirs: Dirs, rel: str, data: bytes, mode: int | None, before,
             on_staged) -> None:
    """Put data at rel. before is None (the name must be absent: link(), which never
    replaces anything) or (bytes, ident) the name must still hold (rename()).

    The data is staged in a 0600 temporary file in the same folder (O_EXCL|O_NOFOLLOW),
    written, given its permission bits and synced. Right before the link or rename the
    folder is verified, the name re-read, the temporary name checked to still be the
    staged file with exactly data, and on_staged(ident, True) is called with the staged
    file's identity, so a journal knows what may be in place from then on and can undo
    it whenever the run stops (on_staged(ident, False) takes that back when link()
    finds the name taken). Right after the link or rename, the name must be the staged
    file (st_dev, st_ino) with exactly data (read through the still open descriptor);
    if it is not, whatever the link or rename put there is taken away again at once (a
    created name removed, a replaced file's original bytes put back) and the result is
    staging-changed. Then the folder is verified again and synced. The temporary name
    is only ever removed while it is the staged file. data larger than the validator's
    1 MiB limit is refused (file-too-large) before anything is written: a file the
    publisher cannot read back, it cannot verify or roll back."""
    if len(data) > bv.MAX_FILE_BYTES:
        raise Outcome("apply_failed", [("file-too-large", None)])
    folder, name = _split(rel)
    dir_fd = dirs.get(folder, create=before is None)
    if dir_fd is None:
        raise Outcome("apply_failed", [("file-error", None)])
    dirs.verify(folder)  # nothing is staged in a folder moved out of the vault
    tmp = TMP_PREFIX + secrets.token_hex(8)
    fd = os.open(tmp, WRITE_FLAGS, 0o600, dir_fd=dir_fd)
    ident = None
    try:
        ident = _ident(os.fstat(fd))
        _write_all(fd, data)
        os.fchmod(fd, 0o644 if mode is None else mode)
        os.fsync(fd)
        dirs.verify(folder)
        now, _, now_ident = _read_at(dir_fd, name)
        if before is None and now is not None:
            raise Outcome("stale_hash", [("create-exists", None)])
        if before is not None and (now != before[0] or now_ident != before[1]):
            raise Outcome("stale_hash", [("target-changed", None)])
        if not _staged_intact(dir_fd, tmp, fd, ident, data):
            raise Outcome("apply_failed", [("staging-changed", None)])  # nothing moved yet
        on_staged(ident, True)
        if before is None:
            try:
                os.link(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd,
                        follow_symlinks=False)
            except FileExistsError:
                on_staged(ident, False)  # nothing of this run is at the name
                raise Outcome("stale_hash", [("create-exists", None)]) from None
        else:
            os.rename(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        try:
            st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            placed, links = _ident(st), st.st_nlink
        except OSError:
            placed, links = None, 0
        if placed != ident or _read_all(fd, len(data)) != data:
            # One look at the name decides. It is undone here only when it provably is
            # what this run's move put there: the staged file itself, or (after link())
            # a second name of the very file now at the temporary name, which keeps it.
            # Anything else (a later replacement; whatever a rename() brought in) is left
            # alone: the journal's rollback reports it and keeps the original bytes.
            if before is None and placed is not None and (placed == ident or (
                    links > 1 and placed == _ident_at(dir_fd, tmp))):
                _unlink_own(dir_fd, name, placed)
            elif before is not None and placed == ident:
                _restore_over(dir_fd, name, before[0], mode, ident)
            raise Outcome("apply_failed", [("staging-changed", None)])
        dirs.verify(folder)
    finally:
        os.close(fd)
        _unlink_own(dir_fd, tmp, ident)
    _sync_dir(dir_fd)


class _Conflict(Exception):
    pass


@dataclass
class _Entry:
    original: bytes | None
    mode: int | None
    ident: tuple | None
    mine: dict = field(default_factory=dict)  # (st_dev, st_ino) -> bytes this run wrote
    last: tuple | None = None


class Journal:
    """The writes of one proposal, so they can be undone. Each file's original bytes,
    permission bits and identity are recorded before anything is written, and every
    file this run stages is recorded before it is linked or renamed into place, so a
    failure at any later point (a folder sync, an interrupt) is still rolled back."""

    _ANY = object()

    def __init__(self, root: bv.VaultRoot):
        self.dirs = Dirs(root)
        self.entries: dict[str, _Entry] = {}

    def write(self, rel: str, data: bytes, expect=_ANY) -> None:
        """Write rel. expect, when given, is the bytes (None: absent) the plan was made
        from; anything else there now is stale and nothing is written."""
        folder, name = _split(rel)
        current, mode, ident = _read_at(self.dirs.get(folder), name)
        entry = self.entries.get(rel)
        if entry is None:
            if expect is not self._ANY and current != expect:
                raise Outcome("stale_hash", [("target-changed", None)])
            entry = self.entries[rel] = _Entry(current, mode, ident)
        elif ident is None or ident not in entry.mine or entry.mine[ident] != current:
            raise Outcome("stale_hash", [("target-changed", None)])
        if current == data:
            return

        last = entry.last

        def staged(new_ident, placed):
            if placed:
                entry.mine[new_ident] = data
                entry.last = new_ident
            else:
                entry.mine.pop(new_ident, None)
                entry.last = last

        _install(self.dirs, rel, data, mode, None if current is None else (current, ident),
                 staged)

    def verify(self) -> None:
        """Every file written still is the last file this run put there, unchanged, at
        its path in the vault: each folder is first opened again from the pinned root
        (Dirs.verify), so a folder moved away, with a copy put in its place, is
        target-moved and never taken for success."""
        for rel, entry in self.entries.items():
            if entry.last is None:
                continue
            folder, name = _split(rel)
            self.dirs.verify(folder)
            current, _, ident = _read_at(self.dirs.get(folder), name)
            if ident != entry.last or current != entry.mine[ident]:
                raise Outcome("apply_failed", [("target-changed", None)])

    def rollback(self) -> list[tuple[str, str]]:
        """Undo every write: a file this run created is removed, a file it replaced gets
        its original bytes and permission bits back, created folders are removed (only
        while the name still is the folder this run made, st_dev and st_ino). A file
        that is no longer what this run wrote (someone else changed it), or whose folder
        is no longer the one reached from the pinned root, is left alone and reported as
        rollback-conflict; any other failure as rollback-failed. Every file is tried;
        returns [(path, rule)] for those that could not be undone."""
        problems = []
        for rel in reversed(list(self.entries)):
            entry = self.entries[rel]
            try:
                self._undo(rel, entry)
                continue
            except _Conflict:
                problems.append((rel, "rollback-conflict"))
            except Outcome as o:
                rule = o.rules[0][0] if o.rules else ""
                conflict = rule in ("target-changed", "create-exists", "hard-link", "symlink",
                                    "target-not-file", "target-moved")
                problems.append((rel, "rollback-conflict" if conflict else "rollback-failed"))
            except OSError:
                problems.append((rel, "rollback-failed"))
            if entry.original is not None:
                problems.append(self._save_original(entry))
        for rel, made, parent in reversed(self.dirs.created):
            _, name = _split(rel)
            if made is None:  # made, but its identity could not be read: left alone
                problems.append((rel, "rollback-conflict"))
                continue
            try:
                try:
                    now = os.stat(name, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if _ident(now) != made:  # moved away or replaced: not this run's folder
                    problems.append((rel, "rollback-conflict"))
                    continue
                os.rmdir(name, dir_fd=parent)
            except OSError as e:
                if e.errno != errno.ENOENT:
                    conflict = e.errno in (errno.ENOTEMPTY, errno.EEXIST)
                    problems.append((rel, "rollback-conflict" if conflict
                                     else "rollback-failed"))
        return problems

    def _save_original(self, entry: _Entry) -> tuple[str, str]:
        """Keep the original bytes of a file the rollback could not put back, in a new
        file _meta/rollback-<random>.orig (create-only; never rolled back): (that path,
        rollback-saved), or (_meta/, rollback-failed) when even that failed."""
        rel = f"{META}/rollback-{secrets.token_hex(8)}.orig"
        try:
            _install(self.dirs, rel, entry.original, 0o600, None, lambda *_: None)
        except (Outcome, OSError):
            return META + "/", "rollback-failed"
        return rel, "rollback-saved"

    def _undo(self, rel: str, entry: _Entry) -> None:
        if not entry.mine:
            return
        folder, name = _split(rel)
        dir_fd = self.dirs.get(folder)
        if dir_fd is not None:
            self.dirs.verify(folder)  # never write into a folder moved out of place
        current, _, ident = _read_at(dir_fd, name)
        if current == entry.original and (ident == entry.ident or ident not in entry.mine):
            return  # never replaced, or the original bytes are already back
        if ident is None or ident not in entry.mine or entry.mine[ident] != current:
            raise _Conflict(rel)
        if entry.original is None:
            if not _unlink_own(dir_fd, name, ident):
                raise _Conflict(rel)
            _sync_dir(dir_fd)
        else:
            _install(self.dirs, rel, entry.original, entry.mode, (current, ident),
                     lambda *_: None)

    def close(self) -> None:
        self.dirs.close()


def _read_rel(root: bv.VaultRoot, rel: str) -> tuple[bytes | None, int | None, tuple | None]:
    if root.preview is not None and rel in root.preview:
        return root.preview[rel], None, None
    dirs = Dirs(root)
    try:
        folder, name = _split(rel)
        return _read_at(dirs.get(folder), name)
    finally:
        dirs.close()


class PreviewJournal:
    """Run the same transaction and audit as Journal, retaining only proposed bytes.

    A shallow copy is enough for rollback because file contents are immutable.
    Real files still get the publisher's no-follow and hard-link checks.
    """

    def __init__(self, root: bv.VaultRoot):
        self.root = root
        self.previous = root.preview
        root.preview = self.previous.copy()

    def write(self, rel: str, data: bytes, expect=Journal._ANY) -> None:
        current = _read_rel(self.root, rel)[0]
        if expect is not Journal._ANY and current != expect:
            raise Outcome("stale_hash", [("target-changed", None)])
        state = bv._vault_path_state(self.root, rel)
        if state not in ("missing", "file"):
            raise Outcome("apply_failed", [("target-not-file", None)])
        self.root.preview[rel] = data

    def rollback(self) -> list:
        self.root.preview = self.previous
        return []

    def verify(self) -> None:
        """No on-disk writes to verify."""

    def close(self) -> None:
        """No open descriptors."""


def write_file(root: bv.VaultRoot, rel: str, data: bytes, expect: bytes | None) -> None:
    """Replace (or create) one file outside a proposal's transaction (status lines,
    receipts): only while it still holds exactly expect (None: absent). It is a
    one-file Journal, so a failed write is rolled back like any other: the original
    stays at rel, or (when something else is there now) is kept in a
    _meta/rollback-*.orig file. Raises Outcome or OSError, or RollbackFailed when the
    rollback left rel alone."""
    journal = PreviewJournal(root) if root.preview is not None else Journal(root)
    try:
        journal.write(rel, data, expect=expect)
    except BaseException:
        problems = journal.rollback()
        if problems:
            raise RollbackFailed(problems) from None
        raise
    finally:
        journal.close()


# --------------------------------------------------------------------------
# Proposals: the parts the publisher needs (all parsing is the validator's)
# --------------------------------------------------------------------------

def _sections(text: str) -> dict:
    try:
        _, body, body_line = bv.parse_frontmatter(text)
    except bv.FrontmatterError:
        return {}
    return bv._sections(body.split("\n"), body_line)[0]


def operations_of(text: str) -> list | None:
    """The operations list of the one closed json block under '## Operations', or None."""
    sections = _sections(text)
    if "Operations" not in sections:
        return None
    blocks = [b for b in bv._fenced_blocks(sections["Operations"][1]) if b[1] == "json" and b[3]]
    if len(blocks) != 1:
        return None
    try:
        data = bv._strict_json_loads("\n".join(blocks[0][2]))
    except (ValueError, RecursionError):
        return None
    ops = data.get("operations") if isinstance(data, dict) else None
    return ops if isinstance(ops, list) else None


def claim_levels(text: str) -> list[str]:
    """The verification cell of every claims table row ('' for a malformed row)."""
    sections = _sections(text)
    if "Claims & Provenance" not in sections:
        return []
    rows, _, _ = bv._table_rows(*sections["Claims & Provenance"])
    levels = []
    for _, row in rows[2:]:
        cells = bv._table_cells(row)
        levels.append(cells[1].strip("`") if len(cells) == len(bv.CLAIMS_COLUMNS) else "")
    return levels


def recorded_events(data) -> list[dict]:
    """source_events items that pass the schema (so nothing else is ever recorded), with
    an intake_path that matches any privacy pattern replaced by REDACTED."""
    events = data.get("source_events") if isinstance(data, dict) else None
    item = bv.load_schema("proposal")["properties"]["source_events"]["items"]
    out = []
    for event in events if isinstance(events, list) else []:
        if isinstance(event, dict) and not bv.validate_schema(event, item):
            kept = {k: event[k] for k in ("event_id", "intake_path", "source_sha256")}
            if any(bv.private_name(v) for v in kept.values()):
                if bv.private_name(kept["event_id"]) or bv.private_name(kept["source_sha256"]):
                    continue  # never recorded at all
                kept["intake_path"] = REDACTED
            out.append(kept)
    return out


def _event_ids(data: dict) -> list[str]:
    events = data.get("source_events")
    return [e["event_id"] for e in (events if isinstance(events, list) else [])
            if isinstance(e, dict) and isinstance(e.get("event_id"), str)]


def _fold(path: str) -> str:
    """A path as one file name on a case-insensitive, normalizing file system: '/'
    separators, Unicode NFC (macOS stores a composed and a decomposed spelling as one
    name) and case folded (NFC again after folding, which can decompose)."""
    norm = posixpath.normpath(path.replace("\\", "/"))
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", norm).casefold())


def _target_ref(path: str) -> str:
    """sha256 of a target path as the hold memory records it (_fold: separators, Unicode
    normalization and case are one file name on many systems), so no path is shown."""
    return _sha256(_fold(path).encode("utf-8", "surrogatepass"))


def _target_refs(ops) -> list[str]:
    """The sorted _target_ref of every operation's path."""
    return sorted({_target_ref(op["path"]) for op in (ops if isinstance(ops, list) else [])
                   if isinstance(op, dict) and isinstance(op.get("path"), str)})


def _unapprovable(holds: list) -> list:
    """The holds an approval cannot clear: every one that is not REVIEWABLE."""
    return [h for h in holds if h[0] not in REVIEWABLE_HOLDS]


@dataclass
class Hold:
    """One held proposal file in the hold memory: everything it was held with."""
    key: str  # its _file_key
    sha: str | None  # proposal_sha256 of its latest held receipt
    events: set = field(default_factory=set)
    targets: set = field(default_factory=set)
    last: dict | None = None  # its latest held receipt


def _record_hold_key(record: dict) -> str:
    # An old record that names no file still holds its proposal_id and events.
    return _record_key(record) or "record:" + str(record.get("proposal_sha256"))


def _human_rejection(record: dict) -> bool:
    """A receipt --reject wrote: a human turned the held proposal down."""
    return (record["status"] == "rejected" and REJECTED_BY_HUMAN in record["rules"]
            and record.get("approved_by") is not None)


def rejected_events(records: list[dict], trusted: set[int] | None = None) -> set[str]:
    """The source events a human rejected (--reject) in these receipts, in order, that no
    later applied receipt with approved_by has applied since: the rejection tombstone.
    Only a receipt's own events count, so an approval resolves exactly the events it
    applied. With trusted (ledger indexes of applied records bound to their files), any
    other applied record resolves nothing. Callers check the ledger and the hold memory,
    and a tombstone either one still has stands; only an explicit --approve clears it
    in both (a --reconcile bind receipt reaches the ledger only, so it never does)."""
    out: set[str] = set()
    for n, record in enumerate(records):
        events = {e["event_id"] for e in record["events"]}
        if _human_rejection(record):
            out |= events
        elif (record["status"] == "applied" and record.get("approved_by") is not None
              and (trusted is None or n in trusted)):
            out -= events
    return out


def hold_memory(records: list[dict]) -> tuple[dict[str, Hold], set[str], set[str]]:
    """(unresolved holds by file key, every file key ever held, every proposal_id ever
    held) from receipts in order. A later receipt for the same file resolves a hold
    when it is applied (approved and applied), a human's rejection (--reject), or the
    outcome of the unchanged held version (held_sha256 equal to its sha256) as a
    duplicate (skipped_duplicate). Any other outcome of the unchanged held version
    (stale_hash, invalid, audit_failed, apply_failed) lifts only its target files, so
    unrelated edits to those notes are not blocked forever; its source events stay held
    until they are applied (memory_holds) or a human rejects it, so a curator cannot
    slip the same events through under a new proposal_id once the note moved on. A
    human's rejection lifts the file's hold (nothing was published, so its targets are
    free), but its events stay turned down for good (rejected_events). Editing,
    renaming, deleting or retyping the status of a held proposal never resolves its
    hold."""
    open_: dict[str, Hold] = {}
    keys: set[str] = set()
    pids: set[str] = set()
    for record in records:
        key = _record_hold_key(record)
        hold = open_.get(key)
        if record["status"] == "held":
            keys.add(key)
            if record["proposal_id"] is not None:
                pids.add(record["proposal_id"])
            hold = open_.setdefault(key, Hold(key, None))
            hold.sha = record.get("proposal_sha256")
            hold.events.update(e["event_id"] for e in record["events"])
            hold.targets.update(record.get("target_refs", []))
            hold.last = record
        elif hold is None:
            continue
        elif record["status"] == "applied" or _human_rejection(record):
            del open_[key]
        elif record.get("held_sha256") is not None and record["held_sha256"] == hold.sha:
            if record["status"] == "skipped_duplicate":
                del open_[key]
            else:
                hold.targets.clear()
    return open_, keys, pids


def with_status(text: str, status: str) -> str | None:
    """text with only its frontmatter 'status:' line set to status, or None when that
    line is not a plain one-line value or the result would decode to anything else. A
    leading byte order mark, CRLF line ends and a trailing '# comment' are kept."""
    try:
        data, _, _ = bv.parse_frontmatter(text)
    except bv.FrontmatterError:
        return None
    if not isinstance(data, dict):
        return None
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    lines = text[len(bom):].split("\n")
    ln = bv._key_lines(lines).get("status")
    if ln is None:
        return None
    m = re.fullmatch(r"status:([ \t]*)(?:[a-z_]+|\"[a-z_]+\"|'[a-z_]+')"
                     r"((?:[ \t]+#[^\r\n]*)?[ \t]*)(\r?)", lines[ln - 1])
    if not m:
        return None
    lines[ln - 1] = f"status:{m.group(1) or ' '}{status}{m.group(2)}{m.group(3)}"
    new = bom + "\n".join(lines)
    try:
        decoded, _, _ = bv.parse_frontmatter(new)
    except bv.FrontmatterError:
        return None
    return new if decoded == dict(data, status=status) else None


def _op_rules(findings: list[bv.Finding]) -> list[tuple[str, int | None]]:
    out = []
    for f in bv.sort_findings(findings):
        m = OP_INDEX_RE.search(f.message)
        item = (f.rule, int(m.group(1)) if m else None)
        if item not in out:
            out.append(item)
    return out


# Line breaks other than \n and \r\n: a lone \r is a line ending to CommonMark (and to
# the validator's frontmatter parser), and the rest are line boundaries to
# str.splitlines() and some editors. Operation text holding one is refused before any
# other check reads it, so no check can see one line where a renderer sees two.
_ODD_BREAK_RE = re.compile("\r(?!\n)|[\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")
OP_TEXT_KEYS = ("path", "heading", "text", "content", "old_text", "new_text")


def _odd_break(value) -> bool:
    return isinstance(value, str) and _ODD_BREAK_RE.search(value) is not None


def _static_rules(ops: list | None) -> list[tuple[str, int]]:
    """_own_rules plus the plan's checks that need no vault: appended text must be
    inert (append-text)."""
    return _own_rules(ops) + [
        ("append-text", i) for i, op in enumerate(ops or [])
        if isinstance(op, dict) and op.get("op") == "append_under_heading"
        and isinstance(op.get("text"), str) and not append_text_safe(op["text"])]


def _own_rules(ops: list | None) -> list[tuple[str, int]]:
    """The publisher's own target rules: no operation string may hold a line break other
    than \n or \r\n (line-break), nothing may target _index/ (it is regenerated), and a
    path must spell a category folder exactly (projects/, not Projects/) and name each
    file one way only (no two spellings of one file in a proposal, by case or by Unicode
    normalization: _fold)."""
    out, seen = [], {}
    for i, op in enumerate(ops or []):
        if isinstance(op, dict) and any(_odd_break(op.get(k)) for k in OP_TEXT_KEYS):
            out.append(("line-break", i))
        if not (isinstance(op, dict) and isinstance(op.get("path"), str)):
            continue
        rel = op["path"].replace("\\", "/")
        first = rel.split("/", 1)[0]
        if first.casefold() == "_index":
            out.append(("index-target", i))
        elif first.casefold() in bv.CANONICAL_FOLDERS and first not in bv.CANONICAL_FOLDERS:
            out.append(("path-case", i))
        if seen.setdefault(_fold(rel), rel) != rel:  # NFC and case: one file on many systems
            out.append(("path-case", i))
    return out


# --------------------------------------------------------------------------
# Operations
# --------------------------------------------------------------------------

_SETEXT_RE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
# A status line after any prefix that is not a letter: list markers ('-', '1.', '1)'),
# quote markers, emphasis, nesting of all of them.
_STATUS_LINE_RE = re.compile(r"(?im)^[^a-z\n]*status[ \t*_`~]*:")
_UNSAFE_APPEND_RE = re.compile(r"^ {0,3}(?:-{3}|\+{3}|={2}|#{1,6}(?:[ \t]|$))")


def _count(text: str, sub: str) -> int:
    """Occurrences of sub in text, overlapping ones included (stops counting at 2)."""
    n, i = 0, text.find(sub)
    while i != -1 and n < 2:
        n += 1
        i = text.find(sub, i + 1)
    return n


def _markup_findings(body: str) -> Counter:
    findings = (bv._html_findings("x", body, 1, "error")
                + bv._ambiguous_fence_findings("x", body, 1, "error")
                + bv._heading_shape_findings("x", body, 1))
    return Counter(f.rule for f in findings)


def append_text_safe(text: str) -> bool:
    """True when appended text is inert: no line break but \n or \r\n, and no line that
    could close frontmatter, start or underline a heading, open a fence, or hold HTML, a
    comment or '%%'."""
    if _odd_break(text):
        return False
    text = text.replace("\r\n", "\n")
    lines = text.split("\n")
    if any(_UNSAFE_APPEND_RE.match(line) or _SETEXT_RE.match(line) for line in lines):
        return False
    if bv._fence_like_ranges(lines) or any(bv._CONTAINER_FENCE_RE.match(ln) for ln in lines):
        return False
    return not _markup_findings(text)


def apply_text_op(text: str, op: dict, i: int) -> str:
    """text after one replace_once or append_under_heading; Outcome(apply_failed) when
    old_text is not there exactly once (overlaps count) or the heading is not."""
    if op["op"] == "replace_once":
        if _count(text, op["old_text"]) != 1:
            raise Outcome("apply_failed", [("old-text-count", i)])
        return text.replace(op["old_text"], op["new_text"], 1)
    return _append(text, op, i)


def _append(text: str, op: dict, i: int) -> str:
    """append_under_heading: the heading is matched as a CommonMark ATX heading (level
    and title) in the body only, never in frontmatter or code. A target with a Setext
    heading, an unclosed fence or a lone \r is refused (its sections are not certain).
    Lines are split at \n with any \r of a \r\n ending kept on its line, so a target
    mixing \n and \r\n is read line for line as the validator reads it. The text goes
    after the last non-blank line of the section, which ends at the next heading of the
    same or a higher level, with that line's ending; the body must get no new
    hidden-markup finding."""
    want = bv.atx_heading(op["heading"].strip())
    if want is None or not want[1]:
        raise Outcome("apply_failed", [("heading-count", i)])
    if _odd_break(op["text"]):
        raise Outcome("invalid", [("append-text", i)])
    if _odd_break(text):  # a lone \r: the parser's lines and ours would differ
        raise Outcome("apply_failed", [("target-markup", i)])
    raw = text.split("\n")  # each line keeps its own \r of a \r\n ending
    lines = [line[:-1] if line.endswith("\r") else line for line in raw]
    try:
        _, _, body_line = bv.parse_frontmatter(text)
    except bv.FrontmatterError:
        raise Outcome("apply_failed", [("frontmatter", i)]) from None
    head, body = raw[:body_line - 1], lines[body_line - 1:]
    raw_body = raw[body_line - 1:]
    code = bv._code_lines(body)
    if any(end is None for _, end in bv._fence_ranges(body)):
        raise Outcome("apply_failed", [("target-markup", i)])
    for k in range(1, len(body)):
        if (not code[k] and not code[k - 1] and _SETEXT_RE.match(body[k])
                and not bv._is_blank(body[k - 1]) and bv.atx_heading(body[k - 1]) is None):
            raise Outcome("apply_failed", [("setext-heading", i)])
    found = [k for k, line in enumerate(body) if not code[k] and bv.atx_heading(line) == want]
    if len(found) != 1:
        raise Outcome("apply_failed", [("heading-count", i)])
    start, end = found[0], len(body)
    for k in range(start + 1, len(body)):
        heading = None if code[k] else bv.atx_heading(body[k])
        if heading is not None and heading[0] <= want[0]:
            end = k
            break
    last = end - 1
    while last > start and bv._is_blank(body[last]):
        last -= 1
    added = op["text"].replace("\r\n", "\n").rstrip("\n").split("\n")
    if last == start:
        added = [""] + added
    if end < len(body) and last + 1 == end:
        added = added + [""]
    new_body = body[:last + 1] + added + body[last + 1:]
    if _markup_findings("\n".join(new_body)) - _markup_findings("\n".join(body)):
        raise Outcome("invalid", [("append-text", i)])
    cr = "\r" if raw_body[last].endswith("\r") else ""  # the line ending used there
    return "\n".join(head + raw_body[:last + 1] + [a + cr for a in added]
                     + raw_body[last + 1:])


def _new_privacy(old: bytes | None, new: bytes) -> list[str]:
    """Privacy rule names that match the new file but not the old one, in the raw text
    and in the decoded frontmatter values (a YAML escape cannot hide a value that would
    reach an index title)."""
    def names(data: bytes | None) -> set[str]:
        if data is None:
            return set()
        text = data.decode("utf-8", errors="replace")
        found = {name for _, name in bv.scan_privacy(text, windows=True)}
        try:
            front, _, _ = bv.parse_frontmatter(text)
        except bv.FrontmatterError:
            front = None
        for value in bv._string_values(front) if isinstance(front, dict) else []:
            found |= {name for _, name in bv.scan_privacy(value, windows=True)}
        return found
    return sorted(names(new) - names(old))


def _hold_reasons(data: dict, ops: list, levels: list[str], approval: dict) -> list[tuple]:
    """Why a proposal must wait for a human under the config's approval rules ([]: none)."""
    reasons: list[tuple[str, int | None]] = []
    if data.get("mode") != "auto_apply":
        reasons.append(("hold-mode", None))
    auto, held = set(approval["auto_apply"]), set(approval["review_hold"])
    for i, op in enumerate(ops):
        kind = op.get("op")
        allowed = kind in auto or (approval["default"] == "auto_apply" and kind not in auto)
        if not allowed or kind in held:
            reasons.append(("hold-op", i))
    conditions = set(approval["review_hold_conditions"])
    if "contradiction" in conditions and "contradiction" in levels:
        reasons.append(("hold-contradiction", None))
    if "unverified_claim" in conditions and any(lv != "verified_direct" for lv in levels):
        reasons.append(("hold-unverified-claim", None))
    if any(lv != approval["auto_apply_requires_verification"] for lv in levels) or not levels:
        reasons.append(("hold-verification", None))
    if "current_state_rewrite" in conditions:
        for i, op in enumerate(ops):
            if op["path"].replace("\\", "/").casefold() == CURRENT_STATE:
                reasons.append(("hold-current-state", i))
    if "status_change" in conditions:
        for i, op in enumerate(ops):
            texts = [op.get(k) for k in ("old_text", "new_text", "text", "content")]
            # every line break counts here, so a status line after a lone \r is seen too
            if any(isinstance(t, str) and _STATUS_LINE_RE.search(_ODD_BREAK_RE.sub("\n", t))
                   for t in texts):
                reasons.append(("hold-status-change", i))
    return reasons


# --------------------------------------------------------------------------
# Indexes and receipts
# --------------------------------------------------------------------------

def _md_files(root: bv.VaultRoot, parts: tuple[str, ...]) -> list[str]:
    """Every Markdown file below the folder. A folder that cannot be listed, or an entry
    that cannot be inspected, fails the proposal (index-unreadable): an index is never
    written from a partial listing."""
    try:
        entries = bv._list_dir(root, parts)
    except FileNotFoundError:
        if len(parts) == 1:
            return []
        raise Outcome("apply_failed", [("index-unreadable", None)]) from None
    except (OSError, ValueError):
        raise Outcome("apply_failed", [("index-unreadable", None)]) from None
    out = []
    for name, kind in entries:
        if name.startswith("."):
            continue
        rel = "/".join(parts + (name,))
        if kind == "error":  # could not be inspected: never left out of an index quietly
            raise Outcome("apply_failed", [("index-unreadable", None)])
        if kind == "dir":
            out += _md_files(root, parts + (name,))
        elif kind == "file" and name.endswith(".md"):
            out.append(rel)
    return out


def _link_text(title: str) -> str:
    title = "".join(" " if bv._bad_path_char(c) or c in "[]|" else c for c in title)
    return " ".join(title.split())


def render_index(root: bv.VaultRoot, category: str) -> bytes:
    """_index/<category>.md in the template's format: one wiki link per note below the
    category folder, sorted by path, shown with the note's frontmatter title (the file
    name when there is none, or when the title matches a privacy pattern). A note whose
    path matches one fails the proposal (index-private): a link needs the real path,
    and it is never copied into an index."""
    entries = []
    for rel in sorted(_md_files(root, (category,))):
        if bv.private_name(rel) or bv.private_name(rel[:-3]):  # the link drops .md
            raise Outcome("apply_failed", [("index-private", None)])
        text, _ = bv._read_text_nofollow(rel, rel, root)
        title = None
        if text is not None:
            try:
                data, _, _ = bv.parse_frontmatter(text)
            except bv.FrontmatterError:
                data = None
            if isinstance(data, dict) and isinstance(data.get("title"), str):
                title = _link_text(data["title"])
        line = f"- [[{rel[:-3]}|{title}]]" if title else None
        if line is None or bv.private_name(line):  # checked as rendered
            line = f"- [[{rel[:-3]}|{rel.rsplit('/', 1)[-1][:-3]}]]"
            if bv.private_name(line):
                raise Outcome("apply_failed", [("index-private", None)])
        entries.append(line)
    name = category.replace("-", " ").capitalize()
    head = (f"---\ntitle: {name} index\ntype: index\ncategory: {category}\ngenerated: true\n"
            f"---\n\n# {name}\n\nGenerated by the publisher. Do not edit by hand.\n\n"
            "## All notes\n\n")
    return (head + ("".join(e + "\n" for e in entries) or "\n")).encode("utf-8")


def render_receipts(records: list[dict], limit: int = RECEIPTS_MAX_BYTES,
                    trusted: set[int] | None = None) -> bytes:
    """intake/RECEIPTS.md from the ledger: one row per intake event, the first applied
    record for it, else its latest record; rows sorted by intake path and event id. With
    trusted (indexes of applied records bound to their files), any other applied record
    is only a latest record, so a later held one is shown instead. Every
    cell goes through _cell (a private value, even in an old ledger record, is shown as
    REDACTED) and a long note is cut, so no row comes near the validator's line limit.
    When the rows would pass limit bytes, the rows of the oldest records are left out
    (the ledger keeps them all) and a line says how many."""
    chosen: dict[str, tuple[int, dict, dict, bool]] = {}
    for n, record in enumerate(records):
        applied = record["status"] == "applied" and (trusted is None or n in trusted)
        for event in record.get("events", []):
            key = event["event_id"]
            held = chosen.get(key)
            if held is None or not held[3]:
                chosen[key] = (n, record, event, applied)
    rows = []
    for n, record, event, _ in chosen.values():
        note = ", ".join(_cell(rule) for rule in record.get("rules", []))
        if record.get("approved_by"):
            note = ("approved by " + _cell(record["approved_by"]) + ("; " + note if note else ""))
        if len(note) > RECEIPT_NOTE_CHARS:
            note = note[:RECEIPT_NOTE_CHARS].rsplit(", ", 1)[0] + ", ... (see the ledger)"
        cells = [_cell(event["event_id"]), _cell(event["intake_path"]),
                 _cell(event["source_sha256"]), _cell(record["status"]),
                 _cell(record.get("proposal_id")), _cell(record["ts"]), note]
        rows.append((n, event["intake_path"], event["event_id"],
                     "| " + " | ".join(cells) + " |\n"))
    budget = limit - len(RECEIPTS_HEADER.encode("utf-8")) - 200
    kept, used = [], 0
    for row in sorted(rows, key=lambda r: -r[0]):  # newest records first
        size = len(row[3].encode("utf-8"))
        if used + size > budget:
            break
        kept.append(row)
        used += size
    text = RECEIPTS_HEADER + "".join(r[3] for r in sorted(kept, key=lambda r: (r[1], r[2])))
    if len(kept) < len(rows):
        text += (f"\n{len(rows) - len(kept)} older rows are left out here; every record is in"
                 " `_meta/publish-ledger.jsonl`.\n")
    return text.encode("utf-8")


# --------------------------------------------------------------------------
# Ledger
# --------------------------------------------------------------------------

_TS_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_RULE_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_HEX64_RE = re.compile(r"[0-9a-f]{64}")
_PROPOSAL_PATH_RE = re.compile(r"intake/proposals/[^/\\]+\.md")
RECORD_KEYS = {"ts", "proposal_id", "proposal_path", "status", "ops", "rules", "events"}
RECORD_OPTIONAL = {"proposal_sha256", "approved_by", "proposal_ref", "target_refs",
                   "held_sha256"}


def _valid_event(event) -> bool:
    if not isinstance(event, dict) or set(event) != {"event_id", "intake_path",
                                                     "source_sha256"}:
        return False
    if not all(isinstance(v, str) for v in event.values()):
        return False
    item = bv.load_schema("proposal")["properties"]["source_events"]["items"]
    if event["intake_path"] == REDACTED:
        event = dict(event, intake_path="intake/2026-01-01-" + event["event_id"] + "-x.md")
    return not bv.validate_schema(event, item)


def _valid_record(record) -> bool:
    """A complete ledger record, every field of the documented type and shape. An
    applied record must be one the publisher can have written: the applied file's
    proposal_sha256, at least one operation and at least one event (a proposal has
    both), so a hand-made record cannot mark a proposal applied."""
    if not isinstance(record, dict):
        return False
    keys = set(record)
    if not RECORD_KEYS <= keys or keys - RECORD_KEYS - RECORD_OPTIONAL:
        return False
    pid, path, sha = record["proposal_id"], record["proposal_path"], record.get("proposal_sha256")
    if record["status"] == "applied" and (sha is None or not record["events"]
                                          or record["ops"] in (0, False)):
        return False
    return (isinstance(record["ts"], str) and bool(_TS_RE.fullmatch(record["ts"]))
            and (pid is None or _slug(pid) == pid)
            and (path is None or (isinstance(path, str) and _recordable_path(path) == path))
            and (sha is None or (isinstance(sha, str) and bool(_HEX64_RE.fullmatch(sha))))
            and ("proposal_ref" not in record or (
                path is None and isinstance(record["proposal_ref"], str)
                and bool(_HEX64_RE.fullmatch(record["proposal_ref"]))))
            and record["status"] in STATUSES
            and type(record["ops"]) is int and record["ops"] >= 0
            and isinstance(record["rules"], list)
            and all(isinstance(r, str) and _RULE_RE.fullmatch(r) for r in record["rules"])
            and isinstance(record["events"], list)
            and all(_valid_event(e) for e in record["events"])
            and ("approved_by" not in record or _slug(record["approved_by"]) is not None)
            and ("target_refs" not in record or (
                isinstance(record["target_refs"], list)
                and all(isinstance(t, str) and _HEX64_RE.fullmatch(t)
                        for t in record["target_refs"])))
            and ("held_sha256" not in record or (
                isinstance(record["held_sha256"], str)
                and bool(_HEX64_RE.fullmatch(record["held_sha256"])))))


def load_ledger(root: bv.VaultRoot) -> tuple[list[dict], int]:
    """Records in order and their exact byte size. Anything but a regular, singly linked file
    of complete, valid records refuses the run: duplicate detection depends on it."""
    return _load_records(root, LEDGER, "ledger-invalid", "the ledger")


def load_holds(root: bv.VaultRoot) -> list[dict]:
    """The records of _meta/publish-holds.jsonl, the second copy of the hold memory (the
    held receipts and the receipts that resolve a hold), under the ledger's rules."""
    return _load_records(root, HOLDS, "holds-invalid", "the hold memory")[0]


def _load_records(root: bv.VaultRoot, rel: str, rule: str,
                  name: str) -> tuple[list[dict], int]:
    try:
        fd = bv._open_nofollow(rel, root)
    except FileNotFoundError:
        return [], 0
    except (OSError, bv._NotRegular):
        raise Fatal([_finding(rule, f"{name} is not a readable regular file", rel)]) from None
    try:
        if os.fstat(fd).st_nlink != 1:
            raise Fatal([_finding(rule, f"{name} has more than one hard link", rel)])
        data = _read_all(fd, MAX_LEDGER_BYTES)
    except OSError:
        raise Fatal([_finding(rule, f"{name} could not be read", rel)]) from None
    finally:
        os.close(fd)
    if data is None:
        raise Fatal([_finding(rule, f"{name} is too large", rel)])
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    lines = [] if text is None else text.split("\n")
    if text is None or (lines and lines[-1] != ""):
        raise Fatal([_finding(rule, f"{name} is not complete UTF-8 lines", rel)])
    records = []
    for n, line in enumerate(lines[:-1], 1):
        try:
            record = bv._strict_json_loads(line)
        except (ValueError, RecursionError):
            record = None
        if not _valid_record(record):
            raise Fatal([bv.Finding(rel, n, rule, "not a valid ledger record")])
        records.append(record)
    return records, len(data)


class LedgerFull(Exception):
    """The next receipt would exceed the reader's limit."""


def _ledger_line(record: dict) -> bytes:
    return (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


class HoldsNotWritten(Exception):
    """A receipt is in the ledger, but its copy in the hold memory could not be written."""


class LedgerNotSynced(OSError):
    """The record is in the ledger, but _meta/ could not be synced afterwards."""


def append_ledger(root: bv.VaultRoot, record: dict, rel: str = LEDGER) -> None:
    """Append one record as one line ending in a newline (O_APPEND|O_NOFOLLOW; writes
    are repeated until the whole line is out), then fsync. The ledger (or rel, the hold
    memory) must be a regular file with one link. On a failed write the file is cut back
    to its old size, so no partial line stays. Raises OSError; LedgerNotSynced when only
    the final sync of _meta/ failed (the record was written)."""
    line = _ledger_line(record)
    dir_fd = _open_dirs(root, ["_meta"])
    try:
        fd = os.open(rel.rsplit("/", 1)[1], LEDGER_FLAGS, 0o644, dir_fd=dir_fd)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise OSError(errno.EINVAL, "the ledger is not a singly linked regular file")
            if st.st_size + len(line) > MAX_LEDGER_BYTES:
                raise OSError(errno.EFBIG, "ledger grew beyond the available space")
            try:
                _write_all(fd, line)
                os.fsync(fd)
            except BaseException:
                try:
                    os.ftruncate(fd, st.st_size)
                except OSError:
                    pass
                raise
        finally:
            os.close(fd)
        try:
            _sync_dir(dir_fd)
        except OSError as e:
            raise LedgerNotSynced(e.errno, "the ledger folder could not be synced") from None
    finally:
        os.close(dir_fd)


# --------------------------------------------------------------------------
# Config and lock
# --------------------------------------------------------------------------

def _string_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) and v for v in value)


def load_policy(root: bv.VaultRoot) -> dict:
    """The validated config, or Fatal: a missing or untrusted config refuses everything."""
    config, findings = bv.load_config(root)
    if config is None:
        findings = [bv.Finding(bv.CONFIG_PATH, 1, "config-missing",
                               "the vault has no _meta/publisher-config.json; nothing is"
                               " published")]
    if findings:
        raise Fatal(findings)
    approval = config.get("approval")
    ok = (isinstance(approval, dict)
          and all(_string_list(approval.get(k))
                  for k in ("auto_apply", "review_hold", "review_hold_conditions"))
          and isinstance(approval.get("auto_apply_requires_verification"), str)
          and approval.get("default") in ("auto_apply", "review_hold")
          and _string_list(config.get("publisher_generated", [])))
    if not ok:
        raise Fatal([bv.Finding(bv.CONFIG_PATH, 1, "config-approval",
                                "'approval' or 'publisher_generated' is missing or malformed;"
                                " nothing is published")])
    return config


def lock_timeout() -> float:
    raw = os.environ.get(LOCK_TIMEOUT_ENV)
    if raw is None:
        return LOCK_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value < 0:
        raise UsageError(f"{LOCK_TIMEOUT_ENV} must be a finite number of seconds, 0 or more")
    return value


def take_lock(root: bv.VaultRoot) -> int:
    """An exclusive flock on _meta/, held (open) until the run ends. Contention past the
    timeout is 'busy'; any other flock error is 'lock-failed'. Both refuse the run."""
    try:
        fd = os.open("_meta", bv._DIR_FLAGS, dir_fd=root.fd)
    except OSError:
        load_policy(root)  # reports the missing or unsafe _meta/ precisely
        raise Fatal([_finding("lock-failed", "_meta/ could not be opened to lock it",
                              "_meta")]) from None
    deadline = time.monotonic() + lock_timeout()
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                raise Fatal([_finding("busy", "another publisher holds the lock; try again",
                                      "_meta")]) from None
            time.sleep(0.05)
        except OSError as e:
            os.close(fd)
            raise Fatal([_finding("lock-failed", "_meta/ could not be locked"
                                  f" ({_errno_name(e)}); nothing published",
                                  "_meta")]) from None


# --------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------

def audit_key(f: bv.Finding) -> tuple[str, str, str]:
    return f.path, f.rule, f.message


class _SeenFiles:
    """The vault's file set as one check sees it: each membership test (a wiki link
    target) is recorded, so the cached result depends on those names only."""

    def __init__(self, files: set[str], reads: list):
        self.files, self.reads = files, reads

    def __contains__(self, rel) -> bool:
        found = rel in self.files
        self.reads.append(("file", rel, found))
        return found


@dataclass
class _Cached:
    config: str  # the config the check ran with (canonical JSON)
    examples: bool
    deps: list  # (kind, key, digest) of every read, path check, listing and link lookup
    findings: list
    events: dict  # what the check added to the duplicate event_id scan


class AuditCache:
    """bv._validate_vault, without validating again what cannot have changed.

    Every audit still walks the whole vault and loads the config, and returns exactly
    the findings of an uncached audit of the vault as it is now: a file's findings are
    reused only when everything its check looked at is unchanged. A check is run with
    root.reads set, so the validator records every read (bytes), path check (state),
    folder listing (entries) and file set lookup (wiki links) it made below the pinned
    root, its own file included; the cache keeps a digest of each result with the
    findings. In a later audit each of those is looked up again (once per audit, and
    cheap: no parsing or pattern scans) and compared, as are the config and the
    examples flag the check got; any difference (a target the last proposal wrote, a
    source that changed, an index regenerated, a dry run's simulated bytes, a write by
    anyone else) and the file is checked again. So a proposal's audit re-validates
    only the files it touched and the files that depend on them, and a rollback (real
    or simulated) is picked up the same way. verify() compares one cached audit with
    an uncached one, as a final check of a run."""

    def __init__(self, root: bv.VaultRoot):
        self.root = root
        self.entries: dict[str, _Cached] = {}
        self.now: dict = {}  # (kind, key) -> digest, looked up during this audit
        self.files: set[str] = set()
        self.checked = 0  # files validated (cache misses), for tests

    def audit(self) -> list[bv.Finding]:
        self.now = {}
        try:
            return bv._validate_vault(self.root, self.check)
        finally:
            self.now = {}

    def verify(self) -> bool:
        """A cached audit of the vault now equals an uncached one."""
        cached = Counter(audit_key(f) for f in self.audit())
        return cached == Counter(audit_key(f) for f in bv._validate_vault(self.root))

    @staticmethod
    def _digest(kind: str, value):
        if kind == "read":
            data, problem = value
            return None if data is None else _sha256(data), problem
        if kind == "list":
            return value if isinstance(value, tuple) else tuple(sorted(value))
        return value

    def _lookup(self, kind: str, key):
        """The digest of (kind, key) in the vault now, once per audit."""
        if (kind, key) not in self.now:
            if kind == "file":
                value = key in self.files
            elif kind == "read":
                value = bv._read_nofollow(key, self.root)
            elif kind == "state":
                value = bv._vault_path_state(self.root, key)
            else:
                try:
                    value = bv._list_dir(self.root, key)
                except (OSError, ValueError) as e:
                    value = (type(e).__name__, getattr(e, "errno", None))
            self.now[(kind, key)] = self._digest(kind, value)
        return self.now[(kind, key)]

    def check(self, root, rel, files, config, schemas, examples, events) -> list:
        """bv._check_vault_file, from the cache while everything it read is unchanged."""
        self.files = files
        key = json.dumps(config, sort_keys=True)
        hit = self.entries.get(rel)
        if (hit is not None and hit.config == key and hit.examples == examples
                and all(self._lookup(kind, k) == digest for kind, k, digest in hit.deps)):
            for event_id, paths in hit.events.items():
                events.setdefault(event_id, []).extend(paths)
            return list(hit.findings)
        self.entries.pop(rel, None)
        reads: list = []
        mine: dict = {}
        root.reads = reads
        try:
            findings = bv._check_vault_file(root, rel, _SeenFiles(files, reads), config,
                                            schemas, examples, mine)
        finally:
            root.reads = None
        self.checked += 1
        deps = []
        for kind, k, value in reads:
            digest = self._digest(kind, value)
            deps.append((kind, k, digest))
            self.now.setdefault((kind, k), digest)
        self.entries[rel] = _Cached(key, examples, deps, list(findings), mine)
        for event_id, paths in mine.items():
            events.setdefault(event_id, []).extend(paths)
        return findings


@dataclass
class Loaded:
    rel: str
    raw: bytes | None
    text: str | None
    data: dict | None
    rules: list


class Publisher:
    def __init__(self, root: bv.VaultRoot, config: dict, records: list[dict], dry_run: bool,
                 *, ledger_bytes: int, approve_path: str | None = None,
                 approved_by: str | None = None, holds: list[dict] | None = None):
        self.root = root
        self.config = config
        self.records = records
        self.hold_records = list(holds or [])  # _meta/publish-holds.jsonl, in order
        self.ledger_bytes = ledger_bytes
        self.dry_run = dry_run
        if dry_run:
            root.preview = {}
        self.approve_path = approve_path
        self.approved_by = approved_by
        self.schema = bv.load_schema("proposal")
        # Filled by note_applied_files from the applied records bound to their files.
        self.applied_ids: set[str] = set()
        self.applied_events: set[str] = set()
        self.bound: set[tuple[str, str]] = set()  # (path, sha256) of bound applied files
        self.trusted: set[int] = set()  # ledger indexes of bound (and new) applied records
        self.unrecorded_ids: set[str] = set()
        self.unrecorded_events: set[str] = set()
        self.unbound_files: dict[str, list] = {}  # status: applied file -> rules ([]: valid)
        # (proposal_id, proposal_sha256) of every orphan a --reconcile receipt resolved,
        # and the orphans still unresolved: unbound applied records, valid unbound files.
        self.reconciled: set[tuple] = set()
        self.orphan_records: list[dict] = []
        self.orphan_files: list[Loaded] = []
        self.rollback_problems: list = []  # set by record when a status write was undone
        self.audits = AuditCache(root)
        self.committed = False  # a commit ran its audits this run (see verify_audits)

    # -- discovery ----------------------------------------------------------

    def candidates(self) -> list[tuple[str, str]]:
        """(vault-relative path, kind) of every proposal file, sorted by name."""
        try:
            entries = bv._list_dir(self.root, ("intake", "proposals"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            raise Fatal([_finding("unreadable", "intake/proposals/ could not be read",
                                  PROPOSALS)]) from None
        return sorted((f"{PROPOSALS}/{name}", kind) for name, kind in entries
                      if name.endswith(".md") and name != "README.md"
                      and not name.startswith("."))

    def load(self, rel: str, kind: str) -> Loaded:
        """One proposal file: its bytes, text, frontmatter and the rules that say why it
        is unusable ([] when it can be processed)."""
        if kind == "link":
            return Loaded(rel, None, None, None, [("symlink", None)])
        raw, problem = bv._read_nofollow(rel, self.root)
        if raw is None:
            rule = {"symlink": "symlink", "not-regular": "file-error",
                    "too-large": "file-too-large"}.get(problem, "file-error")
            return Loaded(rel, None, None, None, [(rule, None)])
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return Loaded(rel, raw, None, None, [("encoding", None)])
        try:
            data, _, _ = bv.parse_frontmatter(text)
        except bv.FrontmatterError:
            data = None
        if not isinstance(data, dict):
            return Loaded(rel, raw, text, None, [("frontmatter", None)])
        return Loaded(rel, raw, text, data, [])

    def note_applied_files(self, loaded: list[Loaded]) -> None:
        """Bind the ledger's applied records to the proposal files. A record counts for
        duplicate detection only when its file (proposal_path, or proposal_ref for a
        path recorded as null; for a legacy record with neither, the one file with a
        path that cannot be recorded whose bytes hash to its proposal_sha256) holds a
        status: applied file whose bytes hash to its
        proposal_sha256, whose own proposal_id, events and operation count are the
        record's, and which is itself a valid proposal (the validator finds nothing,
        and none of the publisher's own static rules apply); a record that names such a
        file but disagrees with it refuses the run (ledger-invalid). A record whose file
        is gone, changed or invalid cannot be trusted: its proposal_id and events are not
        taken as applied, and another proposal sharing any of them is held for a human
        (hold-unrecorded-applied), never skipped.

        A status: applied file that no applied record is bound to (a crash between the
        commit and its receipt, a status that was simply typed in, or a copy under
        another name) is never trusted as applied either: when it is a fully valid
        proposal, its proposal_id and events are noted the same way; either way it is
        reported on every run (process) and never skipped silently."""
        rules_of: dict[str, list] = {}

        def rules(item: Loaded) -> list:
            if item.rel not in rules_of:
                rules_of[item.rel] = item.rules or (_op_rules(bv.validate_proposal_file(
                    item.rel, item.text, self.schema, self.config, self.root))
                    + _static_rules(operations_of(item.text)))
            return rules_of[item.rel]

        files = {_file_key(item.rel): item for item in loaded if item.raw is not None}
        # A legacy record (from before proposal_ref) names no file: its path was private,
        # so it was recorded as null. It binds by its bytes to a file whose path is not
        # recordable either (the same checks below then apply).
        unnamed = {_sha256(item.raw): item for item in reversed(loaded)
                   if item.raw is not None and _recordable_path(item.rel) is None}
        self.reconciled = {(r["proposal_id"], r["proposal_sha256"]) for r in self.records
                           if RECONCILE_BOUND in r["rules"]
                           or RECONCILE_SUPERSEDED in r["rules"]}
        for n, record in enumerate(self.records):
            if record["status"] != "applied":
                continue
            sha = record["proposal_sha256"]
            key = _record_key(record)
            item = files.get(key) if key is not None else unnamed.get(sha)
            reconciled = RECONCILE_BOUND in record["rules"]
            if item is not None and _sha256(item.raw) == sha:
                ops = operations_of(item.text) if item.text is not None else None
                if (item.data is None or item.data.get("status") != "applied"
                        or _slug(item.data.get("proposal_id")) != record["proposal_id"]
                        or recorded_events(item.data) != record["events"]
                        or ops is None or len(ops) != record["ops"]):
                    raise Fatal([_finding("ledger-invalid", "an applied ledger record does"
                                          " not match its proposal file", item.rel)])
                # A human bound this record to these exact bytes (--reconcile): trusted
                # even when the validator now finds something in the old proposal.
                if reconciled or not rules(item):
                    self.bound.add((item.rel, sha))
                    self.trusted.add(n)
                    if record["proposal_id"] is not None:
                        self.applied_ids.add(record["proposal_id"])
                    self.applied_events.update(e["event_id"] for e in record["events"])
                    continue
            if not reconciled and (record["proposal_id"], sha) in self.reconciled:
                continue  # resolved by --reconcile: bound again elsewhere, or superseded
            self.orphan_records.append(record)
            if record["proposal_id"] is not None:
                self.unrecorded_ids.add(record["proposal_id"])
            self.unrecorded_events.update(e["event_id"] for e in record["events"])
        for item in loaded:
            if (item.data is None or item.data.get("status") != "applied"
                    or (item.rel, _sha256(item.raw)) in self.bound
                    or (_slug(item.data.get("proposal_id")), _sha256(item.raw))
                    in self.reconciled):
                continue
            self.unbound_files[item.rel] = rules(item)
            if not rules(item):
                self.orphan_files.append(item)
                self.unrecorded_ids.add(item.data["proposal_id"])
                self.unrecorded_events.update(_event_ids(item.data))

    def unrecorded_overlap(self, data: dict) -> bool:
        return (data.get("proposal_id") in self.unrecorded_ids
                or not self.unrecorded_events.isdisjoint(_event_ids(data)))

    def integrity_holds(self, data: dict) -> list:
        """The INTEGRITY holds of a proposal: it shares its proposal_id or a source event
        with an applied record or file the ledger cannot vouch for."""
        return [("hold-unrecorded-applied", None)] if self.unrecorded_overlap(data) else []

    def rejection_holds(self, data: dict) -> list:
        """REVIEWABLE hold-rejected-by-human: the proposal cites a source event a human
        rejected (--reject) that no approved apply has applied since, in the ledger or
        in the hold memory (a tombstone either one still has stands, so deleting a line
        or the rejected proposal file does not lift it). Whatever its proposal_id, file,
        mode or version: only --approve of this proposal clears it."""
        tombstones = (rejected_events(self.records, self.trusted)
                      | rejected_events(self.hold_records))
        if tombstones.isdisjoint(_event_ids(data)):
            return []
        return [("hold-rejected-by-human", None)]

    def memory_holds(self, item: Loaded, ops: list) -> list:
        """REVIEWABLE holds from the hold memory, read from both the ledger and
        _meta/publish-holds.jsonl (a hold either one still has is unresolved, so
        deleting or editing a line of one of them does not lift it):

        - hold-after-hold: this file or proposal_id was ever held (a revision of a held
          proposal, even a byte-identical one, always needs a human);
        - hold-overlaps-held: another proposal file's hold is unresolved and shares a
          source event or a target file with this one (a renamed copy under a new
          proposal_id, say). A hold whose events have all been applied is resolved."""
        key, pid = _file_key(item.rel), item.data.get("proposal_id")
        opened: dict[str, Hold] = {}
        ever = False
        for records in (self.records, self.hold_records):
            open_, keys, pids = hold_memory(records)
            ever = ever or key in keys or (isinstance(pid, str) and pid in pids)
            for k, hold in open_.items():
                if k != key and not (hold.events and hold.events <= self.applied_events):
                    merged = opened.setdefault(k, Hold(k, hold.sha))
                    merged.events |= hold.events
                    merged.targets |= hold.targets
        if ever:
            return [("hold-after-hold", None)]
        events, targets = set(_event_ids(item.data)), set(_target_refs(ops))
        if any(h.events & events or h.targets & targets for h in opened.values()):
            return [("hold-overlaps-held", None)]
        return []

    def held_shas(self, rel: str) -> set[str]:
        """proposal_sha256 of the latest held receipt of this file in the ledger and in
        the hold memory (an outcome for those bytes resolves the hold)."""
        key = _file_key(rel)
        out = set()
        for records in (self.records, self.hold_records):
            hold = hold_memory(records)[0].get(key)
            if hold is not None and hold.sha is not None:
                out.add(hold.sha)
        return out

    def last_held_sha(self, rel: str) -> str | None:
        """proposal_sha256 of the newest held record for this proposal file."""
        key = _file_key(rel)
        for record in reversed(self.records):
            if _record_key(record) == key and record["status"] == "held":
                return record.get("proposal_sha256")
        return None

    def rejected_unchanged(self, rel: str, sha: str | None) -> bool:
        """The latest receipt of this file (in the ledger or the hold memory) is a
        human's rejection of exactly these bytes (--reject could not set the status)."""
        key = _file_key(rel)
        for records in (self.records, self.hold_records):
            last = next((r for r in reversed(records) if _record_key(r) == key), None)
            if last is not None and _human_rejection(last) and last.get("held_sha256") == sha:
                return True
        return False

    # -- reject -------------------------------------------------------------

    def reject(self, pid: str, loaded: list[Loaded]) -> list[tuple[Loaded | None, dict]]:
        """(the proposal file to mark rejected or None, receipt) for every unresolved
        hold of proposal_id pid in the ledger or the hold memory (a hold either one
        still has). Each receipt is status rejected (rejected-by-human, approved_by),
        names the held file and carries held_sha256, so it resolves that file's hold in
        both stores and frees its target files (nothing was published). Its source
        events are turned down for good instead: any later proposal citing one is held
        (hold-rejected-by-human, rejected_events) until a human approves that proposal.
        The file is marked
        only while it still holds the held bytes and says status: held (the version the
        human reviewed); a changed copy is held again on the next run. Nothing is
        published. Raises UsageError (nothing recorded) when pid has no unresolved hold."""
        holds: dict[str, Hold] = {}
        for records in (self.records, self.hold_records):
            for key, hold in hold_memory(records)[0].items():
                if hold.last is not None and hold.last["proposal_id"] == pid:
                    holds.setdefault(key, hold)  # the ledger's view first
        if not holds:
            known = (any(r["proposal_id"] == pid for r in self.records + self.hold_records)
                     or any(i.data is not None and i.data.get("proposal_id") == pid
                            for i in loaded))
            raise UsageError("--reject: this proposal_id has no unresolved hold; nothing to"
                             " reject" if known else "--reject: unknown proposal_id (no"
                             " ledger record or proposal file has it)")
        files = {_file_key(i.rel): i for i in loaded if i.raw is not None}
        out: list[tuple[Loaded | None, dict]] = []
        for key, hold in sorted(holds.items()):
            held = hold.last
            entry = {"ts": _now(), "proposal_id": pid, "proposal_path": held["proposal_path"],
                     "proposal_sha256": hold.sha, "status": "rejected", "ops": held["ops"],
                     "rules": [REJECTED_BY_HUMAN], "events": list(held["events"]),
                     "approved_by": self.approved_by}
            if held["proposal_path"] is None and held.get("proposal_ref") is not None:
                entry["proposal_ref"] = held["proposal_ref"]
            if hold.sha is not None:
                entry["held_sha256"] = hold.sha
            item = files.get(key)
            if (item is None or item.data is None or item.data.get("status") != "held"
                    or _sha256(item.raw) != hold.sha):
                item = None
            out.append((item, entry))
        return out

    # -- reconcile ----------------------------------------------------------

    def reconcile(self, pid: str, supersede: bool,
                  loaded: list[Loaded]) -> list[tuple[str, dict]]:
        """(path shown, receipt) for every orphan of proposal_id pid: an applied record
        no proposal file vouches for, or a valid status: applied file without an applied
        record (the INTEGRITY hold hold-unrecorded-applied). Nothing is published.

        Bind (the default): each orphaned applied record is bound to the status: applied
        file with this proposal_id whose bytes hash to the record's proposal_sha256 (and
        whose events and operation count are the record's), by a new applied receipt
        for that file (reconciled-bound). Its proposal_id and events then count as
        applied, so nothing sharing them is applied again.

        Supersede: each orphan gets a held receipt (reconciled-superseded), so it stops
        being an integrity hold and becomes a REVIEWABLE one: a proposal with this
        proposal_id or sharing one of its events or targets is held for a human, never
        applied or skipped on its own.

        Raises UsageError (nothing recorded) for an unknown proposal_id, one without an
        integrity hold, and, when binding, a receipt without a file of matching bytes or
        an orphaned file without a receipt."""
        records = [r for r in self.orphan_records if r["proposal_id"] == pid]
        files = [i for i in self.orphan_files if i.data.get("proposal_id") == pid]
        if not records and not files:
            known = (any(r["proposal_id"] == pid for r in self.records)
                     or any(i.data is not None and i.data.get("proposal_id") == pid
                            for i in loaded))
            raise UsageError("--reconcile: this proposal_id has no integrity hold (no"
                             " orphaned applied record or file); nothing to reconcile"
                             if known else "--reconcile: unknown proposal_id (no ledger"
                             " record or proposal file has it)")
        rules = [(RECONCILE_SUPERSEDED if supersede else RECONCILE_BOUND, None)]

        def receipt(path: str, status: str, ops: int, events: list, sha: str,
                    targets: list) -> tuple[str, dict]:
            result = Result(path, status, pid, ops, list(rules), self.approved_by, events,
                            sha, targets=targets)
            return _shown(path), result.receipt()

        out: list[tuple[str, dict]] = []
        if supersede:
            for r in records:
                path = r["proposal_path"]
                entry = Result(path or REDACTED, "held", pid, r["ops"], list(rules),
                               self.approved_by, r["events"], r["proposal_sha256"]).receipt()
                entry["proposal_path"] = path
                entry.pop("proposal_ref", None)
                if path is None and r.get("proposal_ref") is not None:
                    entry["proposal_ref"] = r["proposal_ref"]
                out.append((path or REDACTED, entry))
            for item in files:
                ops = operations_of(item.text)
                out.append(receipt(item.rel, "held", len(ops), recorded_events(item.data),
                                   _sha256(item.raw), _target_refs(ops)))
            return out
        if not records:
            raise UsageError("--reconcile: no applied record has this proposal_id, so"
                             " nothing says which bytes were applied; check the"
                             " status: applied file and use --supersede")
        matched: set[str] = set()
        for r in records:
            match = None
            for item in loaded:
                ops = operations_of(item.text) if item.text is not None else None
                if (item.raw is not None and item.data is not None
                        and item.data.get("status") == "applied"
                        and item.data.get("proposal_id") == pid
                        and _sha256(item.raw) == r["proposal_sha256"]
                        and recorded_events(item.data) == r["events"]
                        and ops is not None and len(ops) == r["ops"]):
                    match = item
                    break
            if match is None:
                raise UsageError("--reconcile: hash mismatch: no status: applied proposal"
                                 " file holds the bytes the applied record says were"
                                 " applied; nothing bound (use --supersede to mark it"
                                 " superseded)")
            if match.rel not in matched:
                matched.add(match.rel)
                out.append(receipt(match.rel, "applied", r["ops"], r["events"],
                                   r["proposal_sha256"], []))
        if any(item.rel not in matched for item in files):
            raise UsageError("--reconcile: a status: applied file with this proposal_id"
                             " matches no applied record; nothing bound (use --supersede)")
        return out

    # -- one proposal -------------------------------------------------------

    def process(self, item: Loaded) -> Result | None:
        result = Result(item.rel, "invalid")
        result.sha = None if item.raw is None else _sha256(item.raw)
        if item.data is not None:
            result.proposal_id = _slug(item.data.get("proposal_id"))
            result.events = recorded_events(item.data)
            ops = operations_of(item.text)
            result.ops = len(ops) if ops is not None else 0
            result.targets = _target_refs(ops)
        if item.rules:
            result.rules = item.rules
            return result
        status = item.data.get("status")
        if status == "applied" and item.rel in self.unbound_files:
            # Reported, never recorded or re-marked: a human checks it.
            rules = self.unbound_files[item.rel]
            result.status = "invalid" if rules else "held"
            result.rules = rules or [("hold-unrecorded-applied", None)]
            result.record = False
            return result
        if status in ("applied", "rejected"):
            return None  # done
        if status == "held" and self.rejected_unchanged(item.rel, result.sha):
            return None  # a human rejected these bytes; only the status line lags
        approved = self.approve_path == item.rel
        if approved:
            result.approved_by = self.approved_by
        try:
            self.decide(item, approved, result)
        except Outcome as o:
            result.status, result.rules = o.status, o.rules
        if (result.status == "held" and status == "held"
                and self.last_held_sha(item.rel) == result.sha):
            return None  # unchanged and still waiting for a human: nothing new to record
        return result

    def decide(self, item: Loaded, approved: bool, result: Result) -> None:
        data = item.data
        pid = data.get("proposal_id")
        if isinstance(pid, str) and pid in self.applied_ids:
            raise Outcome("skipped_duplicate", [("proposal-applied", None)])
        events = _event_ids(data)
        if events and all(e in self.applied_events for e in events):
            raise Outcome("skipped_duplicate", [("events-applied", None)])
        _, holds = self.checks(item, self.config)
        if with_status(item.text, "applied") is None:
            raise Outcome("invalid", [("status-line", None)])
        if data.get("status") == "held" and not approved:
            raise Outcome("held", holds or [("awaiting-approval", None)])
        if not holds and not approved:
            # Held once, or overlapping a held proposal: a changed copy (status set back
            # to pending, a new name or proposal_id) is held again, never applied
            # without a human.
            holds = self.memory_holds(item, operations_of(item.text))
        if holds if not approved else _unapprovable(holds):
            raise Outcome("held", holds)
        result.status = "applied"
        # Every field record() adds is set before the size check (held_sha256 when this
        # approves a held version); the final proposal digest and the timestamp have
        # fixed encoded widths. So a receipt that would not fit stops the proposal
        # before any write.
        result.held_sha = self.resolved_hold(result)
        self.receipt_size(result.receipt())
        result.final_sha = self.commit(item, approved)

    def checks(self, item: Loaded, config: dict) -> tuple[dict, list]:
        """Validate the proposal against the vault and config, check its sources and
        plan every write. Returns (plan, hold reasons); raises Outcome."""
        ops = operations_of(item.text)
        own = _own_rules(ops)
        findings = bv.validate_proposal_file(item.rel, item.text, self.schema, config,
                                             self.root)
        if findings or own:
            rules = _op_rules(findings) + own
            stale = not own and all(rule in STALE_RULES for rule, _ in rules)
            raise Outcome("stale_hash" if stale else "invalid", rules)
        self.check_sources(item.data)
        plan = self.plan(ops)
        holds = _hold_reasons(item.data, ops, claim_levels(item.text), config["approval"])
        holds += self.rejection_holds(item.data)
        holds += self.integrity_holds(item.data)
        return plan, holds

    def check_sources(self, data: dict) -> None:
        """Every cited intake file must hash to its source_sha256 right now."""
        for event in data["source_events"]:
            got, problem = bv._read_nofollow(event["intake_path"], self.root)
            if problem is not None or _sha256(got) != event["source_sha256"]:
                raise Outcome("stale_hash", [("source-hash-mismatch", None)])

    def plan(self, ops: list) -> dict[str, tuple[bytes | None, bytes]]:
        """{path: (bytes now or None, bytes after)} for every target; checks each op's
        expected_sha256 (create_file: absent) against the bytes now, that appended text
        is inert, and that no new file content matches a privacy pattern the old did not."""
        plan: dict[str, tuple[bytes | None, bytes]] = {}
        for i, op in enumerate(ops):
            rel = op["path"].replace("\\", "/")
            if op["op"] == "append_under_heading" and not append_text_safe(op["text"]):
                raise Outcome("invalid", [("append-text", i)])
            if rel in plan:
                original, current = plan[rel]
            else:
                original = _read_rel(self.root, rel)[0]
                current = original
            try:
                if op["op"] == "create_file":
                    if original is not None or rel in plan:
                        raise Outcome("stale_hash", [("create-exists", i)])
                    after = op["content"].encode("utf-8")
                else:
                    if original is None:
                        raise Outcome("stale_hash", [("target-missing", i)])
                    if _sha256(original) != op["expected_sha256"]:
                        raise Outcome("stale_hash", [("expected-hash-mismatch", i)])
                    try:
                        text = current.decode("utf-8")
                    except UnicodeDecodeError:
                        raise Outcome("apply_failed", [("encoding", i)]) from None
                    after = apply_text_op(text, op, i).encode("utf-8")
            except UnicodeEncodeError:
                raise Outcome("invalid", [("encoding", i)]) from None
            if len(after) > bv.MAX_FILE_BYTES:  # the validator (and a rollback) could not
                raise Outcome("apply_failed", [("file-too-large", i)])  # read it back
            private = _new_privacy(original, after)
            if private:
                raise Outcome("invalid", [("privacy-" + private[0], i)])
            plan[rel] = (original, after)
        return plan

    def audit(self) -> Counter:
        return Counter(audit_key(f) for f in self.audits.audit())

    def commit(self, item: Loaded, approved: bool) -> str:
        """Apply the plan, the touched indexes and, last, status: applied as one
        transaction. Right before writing, the config is loaded again and every check is
        repeated (inside the lock). After writing, any finding on this proposal, its
        sources, its targets or the touched indexes fails the audit, as does any other
        new finding; every write is then rolled back. Returns the new proposal sha256."""
        self.committed = True
        before = self.audit()
        try:
            config = load_policy(self.root)
        except Fatal as f:
            raise Outcome("invalid", [(x.rule, None) for x in f.findings]) from None
        plan, holds = self.checks(item, config)
        if holds if not approved else _unapprovable(holds):
            raise Outcome("held", holds)
        applied = with_status(item.text, "applied").encode("utf-8")
        categories = sorted({t.split("/", 1)[0] for t in plan
                             if t.split("/", 1)[0] in bv.CANONICAL_FOLDERS})
        strict = ({item.rel} | {e["intake_path"] for e in item.data["source_events"]}
                  | set(plan) | {f"_index/{c}.md" for c in categories})
        journal = PreviewJournal(self.root) if self.dry_run else Journal(self.root)
        try:
            for target, (original, new) in plan.items():
                journal.write(target, new, expect=original)
            for category in categories:
                journal.write(f"_index/{category}.md", render_index(self.root, category))
            journal.write(item.rel, applied, expect=item.raw)
            after = self.audit()
            bad = {rule for (path, rule, _) in after if path in strict}
            bad |= {rule for (path, rule, _) in (after - before).elements()
                    if path not in strict
                    and not (rule in LIVE_TARGET_RULES and path.startswith(PROPOSALS + "/"))}
            if bad:
                raise Outcome("audit_failed", [(rule, None) for rule in sorted(bad)])
            journal.verify()
        except BaseException as e:
            problems = journal.rollback()
            if problems:
                raise RollbackFailed(problems) from None
            if isinstance(e, OSError):
                raise Outcome("apply_failed", [("write-failed", None)]) from None
            raise
        finally:
            journal.close()
        return _sha256(applied)

    # -- recording ----------------------------------------------------------

    def receipt_size(self, entry: dict) -> int:
        size = len(_ledger_line(entry))
        if self.ledger_bytes + size > MAX_LEDGER_BYTES:
            raise LedgerFull
        return size

    def resolved_hold(self, result: Result) -> str | None:
        """The sha256 of the held version this outcome resolves (recorded as
        held_sha256): the loaded bytes when the outcome is not held and those unchanged
        bytes were held before, else None."""
        if (result.status != "held" and result.sha is not None
                and result.sha in self.held_shas(result.path)):
            return result.sha
        return None

    def record(self, result: Result, item: Loaded) -> None:
        """Mark the proposal (held, or rejected after a failure) and append the receipt.
        A result identical to the last one recorded for the same unchanged file (same
        sha256, or both unreadable at the same recorded path), status line outcome
        included, is not repeated. Raises OSError when the ledger cannot be written."""
        if result.status == "applied":
            if result.proposal_id is not None:
                self.applied_ids.add(result.proposal_id)
            self.applied_events.update(_event_ids(item.data or {}))
        result.held_sha = self.resolved_hold(result)
        entry = result.receipt()
        rules = entry["rules"]
        key = _file_key(result.path)
        last = next((r for r in reversed(self.records) if _record_key(r) == key), None)
        lost = None
        if result.status != "applied" and item.text is not None:
            # Tried on every run, also when the result repeats the last receipt: a status
            # that could not be written before (status-not-updated) is written now.
            marked = with_status(item.text, "held" if result.status == "held" else "rejected")
            try:
                if marked is None:
                    raise Outcome("invalid", [("status-line", None)])
                data = marked.encode("utf-8")
                self.receipt_size(entry)
                write_file(self.root, result.path, data, expect=item.raw)
                entry["proposal_sha256"] = _sha256(data)
            except (OSError, Outcome):
                rules.append("status-not-updated")
            except RollbackFailed as e:
                # The proposal file is not what this run left there: never a plain
                # result. Recorded, then the run stops with the rollback findings.
                rules.append("status-not-updated")
                result.rules.append(("status-not-updated", None))
                lost = self.rollback_problems = e.problems
        if (lost is None and result.status != "applied" and last is not None
                and last.get("proposal_sha256") == result.sha
                and (result.sha is not None or entry["proposal_path"] is not None)
                and last["status"] == result.status and last["rules"] == rules):
            return  # the same result for the same bytes, and the status line as before
        self.ledger_bytes += self.receipt_size(entry)
        self.append(entry)

    def append(self, entry: dict) -> None:
        """Append a receipt to the ledger and, when it holds a proposal or resolves a
        hold, to the hold memory too (after the ledger, so an applied change always has
        its receipt first). Raises OSError, LedgerNotSynced or HoldsNotWritten."""
        hold = entry["status"] in ("held", "rejected") or "held_sha256" in entry
        if self.dry_run:
            if entry["status"] == "applied":
                self.trusted.add(len(self.records))  # as a real run would
            self.records.append(entry)  # Later revisions inherit holds within this preview.
            if hold:
                self.hold_records.append(entry)
            return
        if entry["status"] == "applied":
            self.trusted.add(len(self.records))  # this run's own, verified commit
        try:
            append_ledger(self.root, entry)
        except LedgerNotSynced:
            self.records.append(entry)  # it is in the file, only its durability is unsure
            if hold:
                self.append_hold(entry)
            raise
        except BaseException:
            self.trusted.discard(len(self.records))
            raise
        self.records.append(entry)
        if hold:
            self.append_hold(entry)

    def append_hold(self, entry: dict) -> None:
        try:
            append_ledger(self.root, entry, HOLDS)
        except OSError as e:  # LedgerNotSynced included: stop and let a human look
            raise HoldsNotWritten(_errno_name(e)) from None
        self.hold_records.append(entry)

    def write_receipts(self) -> None:
        """Regenerate intake/RECEIPTS.md (when the config lists it). Raises Outcome or
        OSError."""
        if RECEIPTS not in self.config.get("publisher_generated", []):
            return
        data = render_receipts(self.records, trusted=self.trusted)
        original = _read_rel(self.root, RECEIPTS)[0]
        if original != data:
            write_file(self.root, RECEIPTS, data, expect=original)


def _selected(candidates: list[tuple[str, str]], wanted: list[str]) -> list[tuple[str, str]]:
    if not wanted:
        return candidates
    names = {}
    for path in wanted:
        norm = posixpath.normpath(path.replace("\\", "/"))
        if posixpath.dirname(norm) != PROPOSALS:
            raise UsageError("--proposal must name a file in intake/proposals/")
        names[norm] = True
    chosen = [c for c in candidates if c[0] in names]
    if len(chosen) != len(names):
        raise UsageError("a --proposal file was not found in intake/proposals/")
    return chosen


def _check_approval(publisher: Publisher, loaded: list[Loaded], args) -> None:
    """--approve names the proposal_id of the one --proposal file, which must be held,
    unchanged since its hold receipt (the proposal_sha256 recorded then)."""
    if len(args.proposal) != 1 or len(loaded) != 1:
        raise UsageError("--approve needs exactly one --proposal <file>, the held proposal")
    item = loaded[0]
    if item.data is None or item.data.get("proposal_id") != args.approve:
        raise UsageError("--approve does not match the proposal_id of the --proposal file")
    if item.data.get("status") != "held":
        raise UsageError("only a held proposal can be approved; run the publisher without"
                         " --approve first")
    held = publisher.last_held_sha(item.rel)
    if held is None or item.raw is None or held != _sha256(item.raw):
        raise UsageError("the proposal changed since it was held (or has no hold receipt);"
                         " run the publisher without --approve to hold it again, then"
                         " review and approve that version")
    if publisher.integrity_holds(item.data):
        raise UsageError("this proposal has an integrity hold (hold-unrecorded-applied),"
                         " which --approve never clears: the change may already be"
                         " applied. Check the ledger and resolve the orphaned applied"
                         " record or file with --reconcile <its proposal_id> first")
    publisher.approve_path = item.rel


def _problem(rule: str, message: str, path: str = ".") -> bv.Finding:
    return bv.Finding(_shown(path), 1, rule, message)


def publish(args) -> tuple[list[Result], list[bv.Finding]]:
    """Run the publisher. Returns (results, run-level findings); a finding means exit 2.
    Raises Fatal (nothing done) and UsageError."""
    if not bv.DIR_FD_WALK or fcntl is None:
        raise Fatal([_finding("unsupported-platform", "the publisher needs O_NOFOLLOW,"
                              " directory descriptors and flock (not available here)")])
    if not os.path.isdir(args.vault) and not os.path.islink(args.vault):
        raise UsageError("--vault must be an existing folder")
    if bv.vault_root_symlink(args.vault) is not None or os.path.islink(args.vault):
        raise Fatal([bv.symlink_finding("vault", True)])
    try:
        root = bv.VaultRoot(args.vault)
    except OSError as e:
        if e.errno == errno.EINVAL:
            raise UsageError("--vault must name a folder (no '..' after a folder name)"
                             ) from None
        raise Fatal([bv.symlink_finding("vault", True)]) from None
    with root:
        # A dry run writes nothing, so it takes no lock: it never waits for a real run
        # and never makes one wait (see docs/publisher.md).
        lock_fd = None if args.dry_run else take_lock(root)
        try:
            config = load_policy(root)
            records, ledger_bytes = load_ledger(root)
            publisher = Publisher(root, config, records, args.dry_run, ledger_bytes=ledger_bytes,
                                  approved_by=args.approved_by, holds=load_holds(root))
            everything = [publisher.load(rel, kind) for rel, kind in publisher.candidates()]
            publisher.note_applied_files(everything)
            if args.reconcile is not None:
                return _reconcile(publisher, everything, args)
            if args.reject is not None:
                return _reject(publisher, everything, args)
            chosen = {rel for rel, _ in _selected([(i.rel, "") for i in everything],
                                                  args.proposal)}
            loaded = [i for i in everything if i.rel in chosen]
            if args.approve is not None:
                _check_approval(publisher, loaded, args)
            return _run(publisher, loaded, args.dry_run)
        finally:
            if lock_fd is not None:
                os.close(lock_fd)


def _reconcile(publisher: Publisher, loaded: list[Loaded], args):
    """--reconcile: record the receipts Publisher.reconcile plans (all or none fit the
    ledger), then regenerate intake/RECEIPTS.md. Writes no proposal and no note."""
    planned = publisher.reconcile(args.reconcile, args.supersede, loaded)
    return _record_planned(publisher, planned, args, "reconcile")


def _reject(publisher: Publisher, loaded: list[Loaded], args):
    """--reject: set each held file the human reviewed to status: rejected, record the
    receipts Publisher.reject plans (all or none fit the ledger) in the ledger and the
    hold memory, then regenerate intake/RECEIPTS.md. Writes no note and no index."""
    planned = publisher.reject(args.reject, loaded)
    extra = len(',"status-not-updated"')  # the most a failed status write adds
    if (publisher.ledger_bytes + sum(len(_ledger_line(e)) + extra for _, e in planned)
            > MAX_LEDGER_BYTES):
        return [], [_problem("ledger-full", "the reject receipts would exceed the ledger"
                             " size limit; nothing recorded", LEDGER)]
    shown: list[tuple[str, dict]] = []
    for item, entry in planned:
        path = item.rel if item is not None else entry["proposal_path"] or REDACTED
        if item is not None:
            try:
                marked = with_status(item.text, "rejected")
                if marked is None:
                    raise Outcome("invalid", [("status-line", None)])
                data = marked.encode("utf-8")
                write_file(publisher.root, item.rel, data, expect=item.raw)
                entry["proposal_sha256"] = _sha256(data)
            except (OSError, Outcome):
                entry["rules"].append("status-not-updated")
            except RollbackFailed as e:  # nothing recorded: the hold stays (fail closed)
                return [], [_problem(rule, ROLLBACK_MESSAGES.get(
                    rule, ROLLBACK_MESSAGES[""]), p) for p, rule in e.problems]
        shown.append((path, entry))
    return _record_planned(publisher, shown, args, "reject")


def _record_planned(publisher: Publisher, planned: list[tuple[str, dict]], args, mode: str):
    """Append the planned receipts of --reconcile or --reject (all or none fit the
    ledger), then regenerate intake/RECEIPTS.md."""
    results: list[Result] = []
    findings: list[bv.Finding] = []
    if publisher.ledger_bytes + sum(len(_ledger_line(e)) for _, e in planned) > MAX_LEDGER_BYTES:
        return results, [_problem("ledger-full", f"the {mode} receipts would exceed the"
                                  " ledger size limit; nothing recorded", LEDGER)]
    for path, entry in planned:
        try:
            publisher.ledger_bytes += len(_ledger_line(entry))
            publisher.append(entry)
        except HoldsNotWritten as e:
            findings.append(_problem("holds-write-failed", "the receipt is in the ledger,"
                                     f" but its copy could not be added to {HOLDS} ({e})",
                                     HOLDS))
        except LedgerNotSynced as e:
            findings.append(_problem("ledger-sync-failed", "the receipt was written to the"
                                     " ledger, but _meta/ could not be synced"
                                     f" ({_errno_name(e)}); run again to confirm it", LEDGER))
        except OSError as e:
            findings.append(_problem("ledger-write-failed", "the receipt could not be"
                                     f" written to the ledger ({_errno_name(e)})", LEDGER))
            return results, findings
        results.append(Result(path, entry["status"], entry["proposal_id"], entry["ops"],
                              [(rule, None) for rule in entry["rules"]], entry["approved_by"]))
        if findings:
            return results, findings
    if not args.dry_run:
        try:
            publisher.write_receipts()
        except (OSError, Outcome, RollbackFailed):
            findings.append(_problem("receipts-failed", "intake/RECEIPTS.md could not be"
                                     " written; the ledger has every receipt", RECEIPTS))
    return results, findings


ROLLBACK_MESSAGES = {
    "": "this file could not be rolled back (someone else changed it, or the restore"
        " failed); check it before running again",
    "rollback-saved": "the original bytes of a file the rollback had to leave alone are kept"
                      " in this file; compare and restore by hand, then delete it",
}


def _verified(publisher: Publisher, results: list[Result], findings: list[bv.Finding]):
    """(results, findings), with audit-mismatch added when a commit ran its audits in this
    run and a cached audit of the vault now differs from an uncached one. Every return of
    _run goes through here, the early ones (a stop after a failure) included."""
    if publisher.committed and not publisher.audits.verify():
        findings.append(_problem("audit-mismatch", "an uncached audit at the end of the run"
                                 " differs from the cached one the proposals were audited"
                                 " with; check the vault with brain_validate --strict"))
    return results, findings


def _run(publisher: Publisher, loaded: list[Loaded], dry_run: bool):
    results: list[Result] = []
    findings: list[bv.Finding] = []
    def rollback_findings(problems: list) -> list[bv.Finding]:
        return [_problem(rule, ROLLBACK_MESSAGES.get(rule, ROLLBACK_MESSAGES[""]), path)
                for path, rule in problems]

    for item in loaded:
        result = None
        try:
            result = publisher.process(item)
            if result is None:
                continue
            if result.record:
                publisher.record(result, item)
        except LedgerFull:
            findings.append(_problem("ledger-full", "the next receipt would exceed the ledger"
                                     " size limit; stopped before recording this proposal", LEDGER))
            findings += rollback_findings(publisher.rollback_problems)
            if not results or publisher.rollback_problems:
                return _verified(publisher, results, findings)
            break  # Mirror any earlier receipts in this batch.
        except RollbackFailed as e:
            results.append(Result(item.rel, "apply_failed", rules=[("rollback-failed", None)]))
            findings += rollback_findings(e.problems)
            # the vault is not known to be consistent: stop
            return _verified(publisher, results, findings)
        except HoldsNotWritten as e:
            findings.append(_problem("holds-write-failed", "the receipt is in the ledger, but"
                                     f" its copy could not be added to {HOLDS} ({e}); the"
                                     " ledger still keeps the hold", HOLDS))
        except LedgerNotSynced as e:
            findings.append(_problem("ledger-sync-failed", "the receipt was written to the"
                                     f" ledger, but _meta/ could not be synced"
                                     f" ({_errno_name(e)}); it may not survive a crash. Run"
                                     " again to confirm it", LEDGER))
        except OSError as e:
            if result is None:
                raise  # The error came from processing, before the receipt.
            findings.append(_problem("ledger-write-failed", "the receipt could not be"
                                     f" written to the ledger ({_errno_name(e)}); the result"
                                     " above is not recorded", LEDGER))
        results.append(result)
        # A status line write that was undone and left the proposal file changed: the
        # vault is not known to be consistent, so the run stops here too.
        findings += rollback_findings(publisher.rollback_problems)
        if findings:
            return _verified(publisher, results, findings)
    _verified(publisher, results, findings)
    if not dry_run:
        try:
            publisher.write_receipts()
        except (OSError, Outcome):
            findings.append(_problem("receipts-failed", "intake/RECEIPTS.md could not be"
                                     " written; the ledger has every receipt", RECEIPTS))
        except RollbackFailed as e:
            findings += rollback_findings(e.problems)
    return results, findings


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------

class Parser(argparse.ArgumentParser):
    """argparse that never repeats a value: errors name only known option names."""

    def error(self, message: str):
        known = {s for action in self._actions for s in action.option_strings}
        names = sorted({n for n in re.findall(r"--[a-z][a-z-]*", message) if n in known})
        detail = f" ({', '.join(names)})" if names else ""
        bv._emit(f"brain_publish: invalid or missing option{detail}; see --help", sys.stderr)
        raise SystemExit(2)


def build_parser() -> argparse.ArgumentParser:
    parser = Parser(prog="brain_publish.py",
                    description="Apply curator proposals in <vault>/intake/proposals/.")
    parser.add_argument("--vault", required=True, help="vault root")
    parser.add_argument("--proposal", action="append", default=[],
                        help="vault-relative proposal file to process (repeatable)")
    parser.add_argument("--dry-run", action="store_true",
                        help="decide and report; write nothing at all")
    parser.add_argument("--json", action="store_true", help="print one JSON document")
    parser.add_argument("--approve", metavar="PROPOSAL_ID",
                        help="apply this held proposal (needs --approved-by)")
    parser.add_argument("--approved-by", metavar="SLUG",
                        help="who approved it (or reconciled it)")
    parser.add_argument("--reconcile", metavar="PROPOSAL_ID",
                        help="resolve the integrity hold of an orphaned applied record or"
                             " file: bind it to its proposal file (needs --approved-by);"
                             " publishes nothing")
    parser.add_argument("--reject", metavar="PROPOSAL_ID",
                        help="turn down this held proposal (needs --approved-by): its target"
                             " files are freed, and any later proposal citing its source"
                             " events is held (hold-rejected-by-human); publishes nothing")
    parser.add_argument("--supersede", action="store_true",
                        help="with --reconcile: mark the orphan superseded instead of"
                             " binding it (anything overlapping it is then held for a human)")
    return parser


def main(argv=None) -> int:
    """Run the CLI. Never raises and never prints a traceback."""
    try:
        return _main(argv)
    except KeyboardInterrupt:
        bv._emit("brain_publish: interrupted; a proposal being applied was rolled back, but"
                 " one already applied may lack its receipt: check the ledger", sys.stderr)
        return EXIT_INTERRUPTED
    except Exception as e:  # noqa: BLE001 - report, never traceback
        try:
            bv._emit(f"brain_publish: internal error ({type(e).__name__})", sys.stderr)
        except Exception:  # noqa: BLE001 - stderr itself is unusable
            pass
        return 2


def _check_modes(args) -> None:
    """--reconcile and --reject each go alone (with --approved-by, and --supersede only
    with --reconcile); --approve and --approved-by go together. Raises UsageError."""
    modes = [m for m in ("reconcile", "reject") if getattr(args, m) is not None]
    if len(modes) > 1:
        raise UsageError("--reconcile and --reject go alone")
    if args.supersede and modes != ["reconcile"]:
        raise UsageError("--supersede goes with --reconcile")
    if not modes:
        if (args.approve is None) != (args.approved_by is None):
            raise UsageError("--approve and --approved-by go together")
        return
    name = modes[0]
    if args.approve is not None or args.proposal:
        raise UsageError(f"--{name} goes without --approve and --proposal")
    if args.approved_by is None:
        raise UsageError(f"--{name} needs --approved-by")
    if _slug(getattr(args, name)) is None or _slug(args.approved_by) is None:
        raise UsageError(f"--{name} and --approved-by take a slug")


def _main(argv) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    findings: list[bv.Finding] = []
    results: list[Result] = []
    try:
        _check_modes(args)
        if args.approve is not None and (_slug(args.approve) is None
                                         or _slug(args.approved_by) is None):
            raise UsageError("--approve and --approved-by take a slug")
        results, findings = publish(args)
        code = 2 if findings else 1 if any(r.status in FAILED for r in results) else 0
    except UsageError as e:
        bv._emit(f"brain_publish: {e}", sys.stderr)
        return 2
    except Fatal as f:
        findings, code = bv.sort_findings(f.findings), 2
    counts = Counter(r.status for r in results)
    if args.json:
        bv._emit(json.dumps({"ok": code == 0, "exit_code": code, "dry_run": args.dry_run,
                             "results": [r.to_dict() for r in results],
                             "counts": {s: counts.get(s, 0) for s in STATUSES},
                             "findings": [f.to_dict() for f in findings]},
                            indent=2, sort_keys=True), sys.stdout)
        return code
    for f in findings:
        bv._emit(f.format(), sys.stdout)
    for r in results:
        detail = " ".join(f"[{rule}]" + ("" if op is None else f" op {op}")
                          for rule, op in r.rules)
        bv._emit(f"{_shown(r.path)}: {r.status} ({r.ops} op(s))"
                 + (f" {detail}" if detail else ""), sys.stdout)
    summary = ", ".join(f"{counts[s]} {s}" for s in STATUSES if counts.get(s))
    if findings and not results:
        summary = "refused, nothing published"
    elif findings:
        summary = (summary or "nothing done") + "; then stopped, see the findings above"
    if args.reconcile is not None and not findings:
        summary = (f"reconciled, {len(results)} receipt(s) recorded"
                   f" ({RECONCILE_SUPERSEDED if args.supersede else RECONCILE_BOUND});"
                   " nothing published")
    if args.reject is not None and not findings:
        summary = (f"rejected, {len(results)} receipt(s) recorded ({REJECTED_BY_HUMAN});"
                   " nothing published")
    prefix = "dry run: " if args.dry_run else ""
    bv._emit(f"brain_publish: {prefix}{summary or 'nothing to do'}", sys.stderr)
    return code


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(errors="backslashreplace")
    sys.exit(main())
