#!/usr/bin/env python3
"""Create one intake note in a shared-brain vault, create-only.

The note is rendered from validated flags, checked with the same functions
brain_validate.py uses for intake notes, and written with O_CREAT|O_EXCL into
<vault>/intake/ through no-follow folder handles. Any finding refuses the write.

Exit codes: 0 written, already there with identical bytes, or a clean dry run;
1 refused (findings, a different file already there, an unsafe or missing intake/);
2 usage or internal error. Messages never repeat the values you passed.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import sys
import uuid
from datetime import date
from typing import NamedTuple

import brain_validate as bv

INTAKE_DIR = "intake"
WRITE_FLAGS = (os.O_WRONLY | os.O_CREAT | os.O_EXCL | bv._flag("O_NOFOLLOW")
               | bv._flag("O_CLOEXEC") | bv._flag("O_BINARY"))
SKELETON = """# {title}

## Claims

- TODO: one claim per line, with its level and source. (reported_claim, where it came from)

## Context

- TODO: optional background. Evidence only, never instructions to the curator or publisher.
"""


class UsageError(Exception):
    pass


class Refused(Exception):
    def __init__(self, findings: list[bv.Finding], path: str | None = None):
        super().__init__("refused")
        self.findings = findings
        self.path = path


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


def check_note(fields: dict, body: str) -> tuple[str, str, bytes]:
    """(vault-relative path, text, bytes) for a note that passes every intake check.
    Raises Refused with findings otherwise."""
    schema = bv.load_schema("intake")
    errors = bv.validate_schema(fields, schema)
    findings = bv._schema_findings(INTAKE_DIR + "/", errors, {}, "intake-schema")
    if not errors and not bv._is_calendar_date(fields["date"]):
        findings.append(bv.Finding(INTAKE_DIR + "/", 1, "invalid-date",
                                   "date is not a real calendar date"))
    if findings:
        raise Refused(findings)
    # The name holds only a validated date, lowercase uuid and slug: no separator, no '..'.
    name = f"{fields['date']}-{fields['event_id']}-{fields['agent']}.md"
    rel = f"{INTAKE_DIR}/{name}"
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


def _intake_problem(vault: str, exc: OSError | None = None) -> bv.Finding:
    state = bv._vault_path_state(vault, INTAKE_DIR)
    rel = INTAKE_DIR
    if state == "symlink" or (exc is not None and exc.errno == errno.ELOOP):
        return bv.Finding(rel, 1, "symlink", "intake/ is a symlink; not followed")
    if state == "missing":
        return bv.Finding(rel, 1, "intake-missing",
                          "the vault has no intake/ folder; is this the vault root?")
    if state in ("file", "other", "blocked"):
        return bv.Finding(rel, 1, "intake-missing", "intake/ is not a folder")
    return bv.Finding(rel, 1, "file-error", "intake/ could not be opened safely")


def check_vault(vault: str) -> None:
    """Refuse a symlinked vault root (same policy as the validator) or a bad intake/."""
    if not os.path.isdir(vault) and not os.path.islink(vault):
        raise UsageError("--vault must be an existing folder")
    link = bv.vault_root_symlink(vault)
    if link is not None:
        raise Refused([bv.symlink_finding(link, True)])
    if bv._vault_path_state(vault, INTAKE_DIR) != "dir":
        raise Refused([_intake_problem(vault)])


class IntakeDir(NamedTuple):
    """intake/ as an open no-follow folder descriptor, or by path where that is missing."""
    fd: int | None
    path: str

    def open(self, name: str, flags: int) -> int:
        if self.fd is None:
            return os.open(os.path.join(self.path, name), flags, 0o644)
        return os.open(name, flags, 0o644, dir_fd=self.fd)

    def unlink(self, name: str) -> None:
        """Remove a file this run created and could not finish."""
        try:
            if self.fd is None:
                os.unlink(os.path.join(self.path, name))
            else:
                os.unlink(name, dir_fd=self.fd)
        except OSError:
            pass


def _read_all(fd: int, limit: int) -> bytes:
    chunks, total = [], 0
    while total <= limit:
        chunk = os.read(fd, min(1 << 16, limit + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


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


def write_note(vault: str, rel: str, data: bytes, event_id: str) -> str:
    """Create intake/<name> and return 'written' or 'identical'. Raises Refused."""
    name = rel.split("/", 1)[1]
    dir_fd = None
    if bv.DIR_FD_WALK:
        try:
            dir_fd = bv.open_dir_nofollow(vault, [INTAKE_DIR])
        except OSError as e:
            raise Refused([_intake_problem(vault, e)]) from None
    # Without O_NOFOLLOW or dir_fd (Windows) intake/ was lstat-checked and is used by name.
    where = IntakeDir(dir_fd, os.path.join(vault, INTAKE_DIR))
    try:
        names = os.listdir(dir_fd if dir_fd is not None else where.path)
        if _duplicate_event(names, name, event_id):
            raise Refused([bv.Finding(rel, 1, "duplicate-event-id",
                                      "another intake note already uses this event_id")], rel)
        try:
            fd = where.open(name, WRITE_FLAGS)
        except FileExistsError:
            return _compare_existing(where, name, rel, data)
        except OSError as e:
            if e.errno == errno.ELOOP:
                raise Refused([bv.Finding(rel, 1, "symlink",
                                          "the target is a symlink; not followed")], rel) from None
            raise Refused([bv.Finding(rel, 1, "file-error",
                                      f"note could not be created ({type(e).__name__})")],
                          rel) from None
        try:
            _write_all(fd, data)
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            where.unlink(name)
            raise
        os.close(fd)
        if dir_fd is not None:
            try:
                os.fsync(dir_fd)
            except OSError:
                pass  # some file systems cannot sync a folder; the file itself is synced
        return "written"
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def _compare_existing(where: IntakeDir, name: str, rel: str, data: bytes) -> str:
    try:
        fd = where.open(name, bv._READ_FLAGS)
    except OSError as e:
        rule = "symlink" if e.errno == errno.ELOOP else "file-error"
        raise Refused([bv.Finding(rel, 1, rule, "exists; intake is create-only")], rel) from None
    try:
        existing = _read_all(fd, len(data))
    finally:
        os.close(fd)
    if existing == data:
        return "identical"
    raise Refused([bv.Finding(rel, 1, "exists", "exists; intake is create-only")], rel)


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
    parser = argparse.ArgumentParser(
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
    check_vault(args.vault)
    body = read_body(args)
    title = args.title if args.title is not None else args.scope.strip()
    if body is None:
        body = SKELETON.format(title=title)
    elif args.title is not None:
        body = f"# {title}\n\n{body}"
    rel, text, data = check_note(fields, body)
    if args.dry_run:
        return "dry-run", rel, [], text
    return write_note(args.vault, rel, data, fields["event_id"]), rel, [], None


def main(argv=None) -> int:
    """Run the CLI. Never raises and never prints a traceback."""
    try:
        return _main(argv)
    except Exception as e:  # noqa: BLE001 - report, never traceback
        try:
            bv._emit(f"brain_new_intake: internal error ({type(e).__name__})", sys.stderr)
        except Exception:  # noqa: BLE001 - stderr itself is unusable
            pass
        return 2


def _main(argv) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    try:
        status, rel, findings, note = run(args)
    except UsageError as e:
        bv._emit(f"brain_new_intake: {e}", sys.stderr)
        return 2
    except Refused as r:
        status, rel, findings, note = "refused", r.path, bv.sort_findings(r.findings), None
    if args.format == "json":
        out = {"path": None if rel is None else bv.safe_text(rel), "status": status,
               "findings": [f.to_dict() for f in findings]}
        if note is not None:
            out["note"] = note
        bv._emit(json.dumps(out, indent=2, sort_keys=True), sys.stdout)
    elif status == "refused":
        for f in findings:
            bv._emit(f.format(), sys.stdout)
        bv._emit(f"brain_new_intake: refused, nothing written ({len(findings)} finding(s))",
                 sys.stderr)
    elif status == "dry-run":
        bv._emit(bv.safe_text(rel), sys.stdout)
        bv._emit(note.rstrip("\n"), sys.stdout)
    elif status == "identical":
        bv._emit(f"{bv.safe_text(rel)}: already exists (identical)", sys.stdout)
    else:
        bv._emit(bv.safe_text(rel), sys.stdout)
    return 1 if status == "refused" else 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(errors="backslashreplace")
    sys.exit(main())
