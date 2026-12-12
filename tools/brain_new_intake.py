#!/usr/bin/env python3
"""Create one intake note in a shared-brain vault, create-only.

The note is rendered from validated flags and checked with the same functions
brain_validate.py uses for intake notes. The vault root is opened once without
following symlinks and every later step works relative to that handle: intake/ is
locked, the event_id scan runs, and the note is written to a temporary file and then
published under its final name with link(), which never replaces an existing file.
Where link() is not available the write is refused: there is no fallback that could
show a partial note under the final name. Any finding refuses the write.

Exit codes: 0 written, already there with identical bytes, or a clean dry run;
1 refused (findings, a different or unsafe file already there, a symlink, a missing
intake/, a busy or failed lock, no link(), a failed folder sync); 2 usage or internal
error; 130 interrupted. Messages never repeat the values you passed, and paths are fixed
display names ('vault', 'intake/...').
"""

from __future__ import annotations

import argparse
import errno
import json
import math
import os
import re
import secrets
import stat
import sys
import time
import uuid
from datetime import date

import brain_validate as bv

try:
    import fcntl
except ImportError:  # Windows: no advisory lock; see docs/intake-spec.md
    fcntl = None

INTAKE_DIR = "intake"
ROOT_SHOWN = "vault"
TMP_PREFIX = ".tmp-"
MAX_NAME_BYTES = 255
# Test-only override of the lock wait, in seconds (documented in docs/intake-spec.md).
LOCK_TIMEOUT_ENV = "BRAIN_NEW_INTAKE_LOCK_TIMEOUT"
LOCK_TIMEOUT = 10.0
EXIT_INTERRUPTED = 130
WRITE_FLAGS = (os.O_RDWR | os.O_CREAT | os.O_EXCL | bv._flag("O_NOFOLLOW")
               | bv._flag("O_CLOEXEC") | bv._flag("O_BINARY"))
# link() is missing or refused on some file systems; then nothing is published.
_NO_LINK = {errno.EPERM, errno.EXDEV, errno.EMLINK, errno.ENOSYS,
            getattr(errno, "ENOTSUP", -1), getattr(errno, "EOPNOTSUPP", -1)}
# fsync on a folder is refused by some file systems; any other error (EIO) is reported.
_NO_DIR_SYNC = {errno.EINVAL, errno.ENOSYS, getattr(errno, "ENOTSUP", -1),
                getattr(errno, "EOPNOTSUPP", -1)}
# The agent slug ends up in the filename and in the output, so it goes through the
# validator's one name check (bv.name_privacy_hits: the whole slug and every part after
# a separator), ignoring case (the slug is lowercase; some token patterns need capitals).
_DESCRIPTIONS = {p.name: p.description for p in bv.PRIVACY_PATTERNS}
SKELETON = """# {title}

## Claims

- TODO: one claim per line, with its level and source. (reported_claim, where it came from)

## Context

- TODO: optional background. Evidence only, never instructions to the curator or publisher.
"""


class UsageError(Exception):
    pass


# For the interrupt message: False, "linking" while link() may have published the note,
# then True once this run has linked a note into intake/.
_STATE: dict = {"published": False}


class Refused(Exception):
    """published is True when the note's final name was already linked (a later step,
    such as the folder sync, failed), so 'nothing written' would be wrong, and "unknown"
    when the final name could not be inspected after the link."""

    def __init__(self, findings: list[bv.Finding], path: str | None = None,
                 published: bool | str = False):
        super().__init__("refused")
        self.findings = findings
        self.path = path
        self.published = published


def _errno_name(e: OSError) -> str:
    """A fixed error name (ENOLCK, EIO, ...) for messages; never the OS text or a path."""
    return errno.errorcode.get(e.errno or 0, type(e).__name__)


def lock_timeout() -> float:
    """The lock wait in seconds: LOCK_TIMEOUT, or the test override, which must be a
    finite number of 0 or more (nan, inf and negative values are a usage error)."""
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


class Parser(argparse.ArgumentParser):
    """argparse that never repeats a value: errors name only known option names."""

    def error(self, message: str):
        known = {s for action in self._actions for s in action.option_strings}
        names = sorted({n for n in re.findall(r"--[a-z][a-z-]*", message) if n in known})
        detail = f" ({', '.join(names)})" if names else ""
        bv._emit(f"brain_new_intake: invalid or missing option{detail}; see --help",
                 sys.stderr)
        raise SystemExit(2)


def _scalar(value: str) -> str:
    """A frontmatter scalar that the validator decodes back to exactly value."""
    try:
        if value and bv._parse_value(value, 1) == value and value.strip() == value:
            return value
    except bv.FrontmatterError:
        pass
    return json.dumps(value, ensure_ascii=False)


def render(fields: dict, body: str) -> str:
    lines = ["---"]
    for key in ("source", "agent", "date", "scope", "event_id"):
        value = fields[key]
        lines.append(f"{key}: " + (json.dumps(value, ensure_ascii=False)
                                   if key in ("source", "scope") else _scalar(value)))
    lines += ["---", ""]
    if body and not body.endswith("\n"):
        body += "\n"
    return "\n".join(lines) + "\n" + body


def _flag_findings(fields: dict, schema: dict) -> list[bv.Finding]:
    """Checks on the flags themselves, before any filename is built. Paths are fixed."""
    shown = INTAKE_DIR + "/"
    errors = bv.validate_schema(fields, schema)
    findings = bv._schema_findings(shown, errors, {}, "intake-schema")
    if errors:
        return findings
    if not bv._is_calendar_date(fields["date"]):
        findings.append(bv.Finding(shown, 1, "invalid-date", "date is not a real calendar date"))
    for name in sorted(bv.name_privacy_hits(fields["agent"], any_case=True)):
        findings.append(bv.Finding(shown, 1, f"privacy-{name}",
                                   f"possible {_DESCRIPTIONS[name]} in the agent slug;"
                                   " never put this in the vault"))
    name = _note_name(fields)
    if len(name.encode("utf-8")) > MAX_NAME_BYTES:
        findings.append(bv.Finding(shown, 1, "intake-filename",
                                   f"filename would be longer than {MAX_NAME_BYTES} bytes;"
                                   " use a shorter agent slug"))
    return findings


def _note_name(fields: dict) -> str:
    # Only a validated date, lowercase uuid and slug: no separator, no '..'.
    return f"{fields['date']}-{fields['event_id']}-{fields['agent']}.md"


def check_note(fields: dict, body: str) -> tuple[str, str, bytes]:
    """(vault-relative path, text, bytes) for a note that passes every intake check.
    Raises Refused with findings otherwise."""
    schema = bv.load_schema("intake")
    findings = _flag_findings(fields, schema)
    if findings:
        raise Refused(findings)
    rel = f"{INTAKE_DIR}/{_note_name(fields)}"
    text = render(fields, body)
    try:
        data = text.encode("utf-8")
    except UnicodeEncodeError:
        raise Refused([bv.Finding(rel, 1, "encoding",
                                  "a value or the body is not valid UTF-8")], rel) from None
    if len(data) > bv.MAX_FILE_BYTES:
        raise Refused([bv.Finding(rel, 1, "file-too-large",
                                  f"note would be larger than {bv.MAX_FILE_BYTES} bytes")], rel)
    findings = bv.validate_intake_file(rel, text, schema)
    if not findings:
        try:
            decoded, _, _ = bv.parse_frontmatter(text)
        except bv.FrontmatterError:
            decoded = None
        if decoded != fields:
            findings.append(bv.Finding(rel, 2, "frontmatter",
                                       "frontmatter does not decode back to the given values"))
    if findings:
        raise Refused(findings, rel)
    return rel, text, data


# --------------------------------------------------------------------------
# The vault, opened once
# --------------------------------------------------------------------------

def _root_symlink() -> Refused:
    return Refused([bv.symlink_finding(ROOT_SHOWN, True)])


def _intake_state(root_fd: int | None, root_path: str) -> bv.Finding:
    try:
        if root_fd is not None:
            mode = os.stat(INTAKE_DIR, dir_fd=root_fd, follow_symlinks=False).st_mode
        else:
            mode = os.lstat(os.path.join(root_path, INTAKE_DIR)).st_mode
    except FileNotFoundError:
        return bv.Finding(INTAKE_DIR, 1, "intake-missing",
                          "the vault has no intake/ folder; is this the vault root?")
    except OSError:
        return bv.Finding(INTAKE_DIR, 1, "file-error", "intake/ could not be opened safely")
    if stat.S_ISLNK(mode):
        return bv.Finding(INTAKE_DIR, 1, "symlink", "intake/ is a symlink; not followed")
    if not stat.S_ISDIR(mode):
        return bv.Finding(INTAKE_DIR, 1, "intake-missing", "intake/ is not a folder")
    return bv.Finding(INTAKE_DIR, 1, "file-error", "intake/ could not be opened safely")


class Intake:
    """intake/ of one vault: an O_NOFOLLOW folder descriptor opened relative to the vault
    root's descriptor (itself opened once with O_NOFOLLOW), or, where dir_fd is missing
    (Windows), a path that was lstat-checked. Every file operation goes through it."""

    def __init__(self, vault: str):
        if not os.path.isdir(vault) and not os.path.islink(vault):
            raise UsageError("--vault must be an existing folder")
        if bv.vault_root_symlink(vault) is not None:
            raise _root_symlink()
        # Pinned like the publisher and the validator pin it: never lexically
        # normalized first (alias/../vault would name another folder than the system
        # opens when alias is a symlink), and '..' after a folder name is refused.
        try:
            head, tail = bv._split_root(vault)
        except ValueError:
            raise UsageError("--vault must name a folder (no '..' after a folder name)"
                             ) from None
        root = os.path.join(head, tail)
        self.path = os.path.join(root, INTAKE_DIR)
        self.fd: int | None = None
        if not bv.DIR_FD_WALK:
            if os.path.islink(root):
                raise _root_symlink()
            if bv._vault_path_state(root, INTAKE_DIR) != "dir":
                raise Refused([_intake_state(None, root)])
            return
        try:
            root_fd = bv.open_root_fd(root)[0]
        except OSError as e:
            # Linux reports a symlink opened with O_DIRECTORY|O_NOFOLLOW as ENOTDIR.
            if e.errno in (errno.ELOOP, errno.EMLINK) or os.path.islink(root):
                raise _root_symlink() from None
            raise UsageError("--vault must be an existing folder") from None
        try:
            if not stat.S_ISDIR(os.fstat(root_fd).st_mode):
                raise UsageError("--vault must be an existing folder")
            try:
                self.fd = os.open(INTAKE_DIR, bv._DIR_FLAGS, dir_fd=root_fd)
            except OSError:
                raise Refused([_intake_state(root_fd, root)]) from None
        except BaseException:
            os.close(root_fd)
            raise
        self.root_fd: int | None = root_fd  # kept, so verify() can look intake/ up again

    def close(self) -> None:
        for attr in ("fd", "root_fd"):
            fd = getattr(self, attr, None)
            if fd is not None:
                os.close(fd)
                setattr(self, attr, None)

    def verify(self, rel: str) -> None:
        """intake/ looked up again from the pinned vault root (not through a symlink) must
        still be the folder this run holds open (st_dev, st_ino); else Refused
        (intake-moved): a folder moved out of the vault is never written into."""
        if self.fd is None or getattr(self, "root_fd", None) is None:
            return
        try:
            now = os.stat(INTAKE_DIR, dir_fd=self.root_fd, follow_symlinks=False)
            held = os.fstat(self.fd)
            same = (stat.S_ISDIR(now.st_mode)
                    and (now.st_dev, now.st_ino) == (held.st_dev, held.st_ino))
        except OSError:
            same = False
        if not same:
            raise Refused([bv.Finding(rel, 1, "intake-moved",
                                      "intake/ was moved or replaced while writing; nothing"
                                      " written")], rel)

    def _at(self, name: str) -> dict:
        return {} if self.fd is None else {"dir_fd": self.fd}

    def _name(self, name: str) -> str:
        return name if self.fd is not None else os.path.join(self.path, name)

    def open(self, name: str, flags: int) -> int:
        return os.open(self._name(name), flags, 0o644, **self._at(name))

    def remove_own(self, name: str, ident: tuple[int, int]) -> bool:
        """Remove name only while it is still the regular file identified by ident
        ((st_dev, st_ino) of a file this run created), checked just before the unlink.
        Anything else at that name is left alone. True when the name is gone (removed,
        or not there); False when something else is there or the removal failed."""
        try:
            now = self.stat(name)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if not (stat.S_ISREG(now.st_mode) and (now.st_dev, now.st_ino) == ident):
            return False
        try:
            os.unlink(self._name(name), **self._at(name))
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return True

    def ident(self, name: str) -> tuple[int, int] | None:
        """(st_dev, st_ino) of name, not through a symlink; None when it cannot be seen."""
        try:
            now = self.stat(name)
        except OSError:
            return None
        return now.st_dev, now.st_ino

    def holds(self, name: str, ident: tuple[int, int]) -> bool:
        """True when name is (not via a symlink) the regular file identified by ident."""
        try:
            now = self.stat(name)
        except OSError:
            return False
        return stat.S_ISREG(now.st_mode) and (now.st_dev, now.st_ino) == ident

    def taken(self, name: str) -> bool:
        """True when anything (file, folder, symlink, ...) already has this name, or the
        lookup fails for any reason but ENOENT."""
        try:
            self.stat(name)
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return True

    def link(self, src: str, dst: str) -> None:
        if self.fd is None:
            os.link(self._name(src), self._name(dst))
        else:
            os.link(src, dst, src_dir_fd=self.fd, dst_dir_fd=self.fd, follow_symlinks=False)

    def stat(self, name: str) -> os.stat_result:
        return os.stat(self._name(name), follow_symlinks=False, **self._at(name))

    def names(self) -> list[str]:
        return os.listdir(self.fd if self.fd is not None else self.path)

    def sync(self) -> None:
        """fsync intake/. A file system that cannot sync a folder at all (EINVAL,
        ENOTSUP, ...) is accepted, as the file itself was synced; any other error, such
        as EIO, is raised."""
        if self.fd is not None:
            try:
                os.fsync(self.fd)
            except OSError as e:
                if e.errno not in _NO_DIR_SYNC:
                    raise

    def lock(self, rel: str) -> None:
        """Exclusive advisory lock on intake/, held until close(). Without fcntl or
        dir_fd (Windows) there is no lock (documented). Any flock error other than
        contention (ENOLCK, EBADF, ...) refuses the write: it never goes ahead unlocked."""
        if fcntl is None or self.fd is None:
            return
        deadline = time.monotonic() + lock_timeout()
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Refused([bv.Finding(rel, 1, "busy",
                                              "another writer holds the intake/ lock; try"
                                              " again")], rel) from None
                time.sleep(0.05)
            except OSError as e:
                raise Refused([bv.Finding(rel, 1, "lock-failed",
                                          f"intake/ could not be locked ({_errno_name(e)});"
                                          " nothing written")], rel) from None


# --------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------

def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _duplicate_event(names: list[str], name: str, event_id: str) -> bool:
    for other in names:
        m = bv.INTAKE_NAME_RE.match(other)
        if other != name and m and m.group(2) == event_id:
            return True
    return False


def _exists(rel: str) -> Refused:
    return Refused([bv.Finding(rel, 1, "exists", "exists; intake is create-only")], rel)


def _compare_existing(intake: Intake, name: str, rel: str, data: bytes) -> str:
    """'identical' when the existing leaf is a regular file with exactly these bytes;
    anything else (different bytes, a folder, pipe or symlink, a read error) refuses."""
    if not hasattr(os, "O_NOFOLLOW"):
        raise _exists(rel)  # cannot open the leaf without possibly following a symlink
    try:
        fd = intake.open(name, bv._READ_FLAGS)
    except OSError:
        raise _exists(rel) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise _exists(rel)
        existing, total = [], 0
        while total <= bv.MAX_FILE_BYTES:
            chunk = os.read(fd, min(1 << 16, bv.MAX_FILE_BYTES + 1 - total))
            if not chunk:
                break
            existing.append(chunk)
            total += len(chunk)
    except OSError:
        raise _exists(rel) from None
    finally:
        os.close(fd)
    if b"".join(existing) == data:
        return "identical"
    raise _exists(rel)


class _StageFailed(Exception):
    """Staging failed (error: the exception class name); cleaned is False when the
    temporary file it created could not be removed again."""

    def __init__(self, error: str, cleaned: bool):
        super().__init__(error)
        self.error = error
        self.cleaned = cleaned


def _stage(intake: Intake, tmp: str, data: bytes) -> tuple[int, tuple[int, int]]:
    """Create tmp with O_EXCL|O_NOFOLLOW, write data and fsync it. Returns the still open
    descriptor and the file's identity (st_dev, st_ino). On failure only that file is
    removed (if its identity is known) and _StageFailed says whether that worked (an
    interrupt is re-raised as it is)."""
    fd = intake.open(tmp, WRITE_FLAGS)
    ident = None
    try:
        st = os.fstat(fd)
        ident = (st.st_dev, st.st_ino)
        _write_all(fd, data)
        os.fsync(fd)
    except BaseException as e:
        os.close(fd)
        cleaned = ident is not None and intake.remove_own(tmp, ident)
        if isinstance(e, OSError):
            raise _StageFailed(type(e).__name__, cleaned) from None
        raise
    return fd, ident


def _read_back(fd: int, limit: int) -> bytes:
    """The file's bytes through the descriptor, from offset 0, at most limit + 1."""
    if hasattr(os, "pread"):
        chunks, total = [], 0
        while total <= limit:
            chunk = os.pread(fd, min(1 << 16, limit + 1 - total), total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks)
    os.lseek(fd, 0, os.SEEK_SET)
    return os.read(fd, limit + 1)


def _cleanup_warning(rel: str) -> bv.Finding:
    return bv.Finding(rel, 1, "cleanup-failed", "a temporary .tmp- file in intake/ could not"
                      " be removed; the validator reports it, remove it by hand", "warning")


def _check_linked(intake: Intake, name: str, tmp: str, rel: str, fd: int,
                  ident: tuple[int, int], data: bytes) -> None:
    """After the link: the final name must be the staged file (st_dev, st_ino) holding
    exactly data, read back through the open descriptor. One look at the name decides
    everything: it is removed again only when that look shows the staged file itself,
    or the very file at the temporary name (a file swapped in there before the link:
    the link made a second name for it, so removing that name loses nothing), and only
    while it still is that file (remove_own checks the same identity again). Anything
    else at the name is left alone. A look that fails is "may have been published",
    never "nothing written". Raises Refused unless the note is intact."""
    try:
        now = intake.stat(name)
    except FileNotFoundError:
        _STATE["published"] = False
        raise Refused([bv.Finding(rel, 1, "file-error", "the final name was removed by"
                                  " someone else right after the link; nothing published")],
                      rel) from None
    except OSError as e:
        _STATE["published"] = "unknown"
        raise Refused([bv.Finding(rel, 1, "file-error", "the final name could not be checked"
                                  f" after the link ({_errno_name(e)}); the note may have"
                                  " been published. Check intake/ for it before running"
                                  " again with the same --date and --event-id")],
                      rel, published="unknown") from None
    at_name = (now.st_dev, now.st_ino)
    if not (stat.S_ISREG(now.st_mode) and at_name == ident):
        _STATE["published"] = False
        # The same file as the temporary name: what this run's link() created.
        linked = intake.ident(tmp) == at_name and now.st_nlink > 1
        if linked and intake.remove_own(name, at_name):
            raise Refused([bv.Finding(rel, 1, "file-error", "the staged note was replaced"
                                      " before the link; the linked name was removed again"
                                      " (the replacement is left at the temporary name)")],
                          rel)
        raise Refused([bv.Finding(rel, 1, "file-error", "the final name does not hold this"
                                  " run's note (the staged file was replaced, or the name"
                                  " was replaced after the link) and was left alone; check"
                                  " it by hand")], rel)
    try:
        intact = _read_back(fd, len(data)) == data
    except OSError:
        intact = False  # could not be read back: never reported as written
    if intact:
        return
    if intake.remove_own(name, ident):
        _STATE["published"] = False
        raise Refused([bv.Finding(rel, 1, "file-error", "the linked note was changed or"
                                  " unreadable right after the link and was removed again;"
                                  " nothing published")], rel)
    _STATE["published"] = "unknown"
    raise Refused([bv.Finding(rel, 1, "file-error", "the linked note was changed or unreadable"
                              " right after the link and could not be removed again; the"
                              " final name may still hold it, check it by hand")],
                  rel, published="unknown")


def _publish(intake: Intake, name: str, rel: str, data: bytes) -> tuple[str, list]:
    """Stage the note in a temporary file, then link it to name (never replacing
    anything) and remove the temporary name. The staged file's descriptor stays open
    and its identity is held from creation: after the link the final name must be that
    file (st_dev, st_ino) holding exactly data, read back through the descriptor;
    otherwise the name is removed again only while it is the staged file itself
    (anything else there is never removed) and nothing is published (_check_linked).
    intake/ is checked against the vault root right before the link. Cleanup removes
    only the staged file; a failed cleanup is reported as a warning, also next to a
    refusal. Without link() nothing is published.
    Returns ('written' or 'identical', warnings)."""
    tmp = TMP_PREFIX + secrets.token_hex(8)
    try:
        fd, ident = _stage(intake, tmp, data)
    except (OSError, _StageFailed) as e:
        error = e.error if isinstance(e, _StageFailed) else type(e).__name__
        found = [bv.Finding(rel, 1, "file-error", f"note could not be written ({error})")]
        if isinstance(e, _StageFailed) and not e.cleaned:
            found.append(_cleanup_warning(rel))
        raise Refused(found, rel) from None
    warnings: list = []
    refused = None
    try:
        if not intake.holds(tmp, ident):
            raise Refused([bv.Finding(rel, 1, "file-error", "the staged note was replaced"
                                      " before publishing; nothing published")], rel)
        intake.verify(rel)
        _STATE["published"] = "linking"  # from here an interrupt may follow the link
        try:
            intake.link(tmp, name)
        except FileExistsError:
            _STATE["published"] = False
            return _compare_existing(intake, name, rel, data), warnings
        except (OSError, NotImplementedError) as e:
            _STATE["published"] = False
            if isinstance(e, NotImplementedError) or e.errno in _NO_LINK:
                raise Refused([bv.Finding(rel, 1, "publish-unsupported",
                                          "this file system does not support link(), so the"
                                          " note cannot be published atomically; nothing"
                                          " written")], rel) from None
            raise Refused([bv.Finding(rel, 1, "file-error",
                                      f"note could not be published ({type(e).__name__})")],
                          rel) from None
        _STATE["published"] = True
        _check_linked(intake, name, tmp, rel, fd, ident, data)
    except Refused as r:
        refused = r
        raise
    finally:
        os.close(fd)
        if not intake.remove_own(tmp, ident):
            (warnings if refused is None else refused.findings).append(_cleanup_warning(rel))
    try:
        intake.sync()
    except OSError as e:
        raise Refused([bv.Finding(rel, 1, "sync-failed",
                                  "the note was published but intake/ could not be synced"
                                  f" ({_errno_name(e)}); it may not survive a crash. Run"
                                  " again to confirm it")] + warnings,  # cleanup-failed kept
                      rel, published=True) from None
    return "written", warnings


def write_note(intake: Intake, rel: str, data: bytes, event_id: str) -> tuple[str, list]:
    """Lock intake/, refuse a used event_id, publish. Returns ('written' or 'identical',
    warnings). An identical retry syncs intake/ again, so a retry after sync-failed
    really confirms the note."""
    name = rel.split("/", 1)[1]
    intake.lock(rel)
    intake.verify(rel)
    if _duplicate_event(intake.names(), name, event_id):
        raise Refused([bv.Finding(rel, 1, "duplicate-event-id",
                                  "another intake note already uses this event_id")], rel)
    if intake.taken(name):  # a retry needs no staging (and no free space)
        status = _compare_existing(intake, name, rel, data)
        try:
            intake.sync()
        except OSError as e:
            raise Refused([bv.Finding(rel, 1, "sync-failed",
                                      "the note exists but intake/ could not be synced"
                                      f" ({_errno_name(e)}); run again to confirm it")],
                          rel, published=True) from None
        return status, []
    return _publish(intake, name, rel, data)


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------

def read_body(args) -> str | None:
    """The body text, or None for the skeleton. Raises Refused for a non-UTF-8 body."""
    if args.body is not None:
        return args.body
    if args.body_file is None:
        return None
    try:
        if args.body_file == "-":
            raw = sys.stdin.buffer.read(bv.MAX_FILE_BYTES + 1)
        else:
            with open(args.body_file, "rb") as f:
                raw = f.read(bv.MAX_FILE_BYTES + 1)
    except OSError as e:
        raise UsageError(f"--body-file could not be read ({type(e).__name__})") from None
    if len(raw) > bv.MAX_FILE_BYTES:
        raise Refused([bv.Finding("--body-file", 1, "file-too-large",
                                  f"body is larger than {bv.MAX_FILE_BYTES} bytes")])
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused([bv.Finding("--body-file", 1, "encoding",
                                  "body is not valid UTF-8")]) from None


def build_parser() -> argparse.ArgumentParser:
    parser = Parser(
        prog="brain_new_intake.py",
        description="Create one intake note in <vault>/intake/ (create-only).",
    )
    parser.add_argument("--vault", required=True, help="vault root (the folder holding intake/)")
    parser.add_argument("--agent", required=True, help="agent slug: lowercase, digits, hyphens")
    parser.add_argument("--scope", required=True, help="what the note is about")
    parser.add_argument("--source", required=True, help="where the claims came from")
    parser.add_argument("--date", help="YYYY-MM-DD (default: today, local time)")
    parser.add_argument("--event-id", help="lowercase uuid (default: a new random uuid4)")
    parser.add_argument("--title", help="H1 title (default: the scope)")
    body = parser.add_mutually_exclusive_group()
    body.add_argument("--body", help="note body text")
    body.add_argument("--body-file", help="read the body from this file, or '-' for stdin")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the path and note; write nothing")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    return parser


def run(args) -> tuple[str, str | None, list[bv.Finding], str | None]:
    """(status, path, findings, note text for a dry run)."""
    if args.title is not None and ("\n" in args.title or "\r" in args.title):
        raise UsageError("--title must be one line")
    fields = {
        "source": args.source,
        "agent": args.agent,
        "date": args.date if args.date is not None else date.today().isoformat(),
        "scope": args.scope,
        "event_id": args.event_id if args.event_id is not None else str(uuid.uuid4()),
    }
    intake = Intake(args.vault)
    try:
        body = read_body(args)
        title = args.title if args.title is not None else args.scope.strip()
        if body is None:
            body = SKELETON.format(title=title)
        elif not body.removeprefix("\ufeff").strip():
            body = ""  # Let the validator report empty-body before adding a title.
        elif args.title is not None:
            body = f"# {title}\n\n{body}"
        rel, text, data = check_note(fields, body)
        if args.dry_run:
            return "dry-run", rel, [], text
        status, warnings = write_note(intake, rel, data, fields["event_id"])
        return status, rel, warnings, None
    finally:
        intake.close()


def _preview(note: str) -> str:
    """The note for a terminal: control and format characters escaped, newlines kept."""
    return "\n".join(bv.safe_text(line, None) for line in note.rstrip("\n").split("\n"))


def main(argv=None) -> int:
    """Run the CLI. Never raises and never prints a traceback."""
    try:
        return _main(argv)
    except KeyboardInterrupt:
        if _STATE["published"] in ("linking", "unknown"):
            bv._emit("brain_new_intake: interrupted while the note was being linked into"
                     " intake/; it may have been published. Run again with the same --date"
                     " and --event-id to confirm it", sys.stderr)
        elif _STATE["published"]:
            bv._emit("brain_new_intake: interrupted after the note was linked into intake/;"
                     " run again with the same --date and --event-id to confirm it",
                     sys.stderr)
        else:
            bv._emit("brain_new_intake: interrupted; no note was published", sys.stderr)
        return EXIT_INTERRUPTED
    except Exception as e:  # noqa: BLE001 - report, never traceback
        try:
            bv._emit(f"brain_new_intake: internal error ({type(e).__name__})", sys.stderr)
        except Exception:  # noqa: BLE001 - stderr itself is unusable
            pass
        return 2


def _main(argv) -> int:
    _STATE["published"] = False
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    published = False
    try:
        status, rel, findings, note = run(args)
    except UsageError as e:
        bv._emit(f"brain_new_intake: {e}", sys.stderr)
        return 2
    except Refused as r:
        status, rel, findings, note = "refused", r.path, bv.sort_findings(r.findings), None
        published = r.published
    shown = (None if rel is None  # the one name check for every emitted value
             else bv.REDACTED if bv.private_name(rel) else bv.safe_text(rel, None))
    if args.format == "json":
        out = {"path": shown, "status": status, "findings": [f.to_dict() for f in findings]}
        if note is not None:
            out["note"] = note
        bv._emit(json.dumps(out, indent=2, sort_keys=True), sys.stdout)
    elif status == "refused":
        for f in findings:
            bv._emit(f.format(), sys.stdout)
        summary = ("the note may have been published; check intake/ before running again"
                   if published == "unknown"
                   else "the note was published, but a later step failed" if published
                   else "nothing written")
        bv._emit(f"brain_new_intake: refused, {summary} ({len(findings)} finding(s))",
                 sys.stderr)
    elif status == "dry-run":
        bv._emit(shown, sys.stdout)
        bv._emit(_preview(note), sys.stdout)
    elif status == "identical":
        bv._emit(f"{shown}: already exists (identical)", sys.stdout)
    else:
        bv._emit(shown, sys.stdout)
    if status in ("written", "identical") and args.format != "json":
        for f in findings:
            bv._emit(f.format(), sys.stderr)
    return 1 if status == "refused" else 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(errors="backslashreplace")
    sys.exit(main())
