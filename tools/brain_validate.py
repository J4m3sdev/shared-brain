#!/usr/bin/env python3
"""Validate a shared-brain vault (intake notes, proposals, notes, links).

Standard library only. Rules for intake and proposal frontmatter live in
schemas/*.schema.json; this file implements a small validator for the JSON
Schema keywords those files use, a parser for a small YAML subset, and the
privacy pattern table that other tools can import.
"""

from __future__ import annotations

import argparse
import bisect
import errno
import hashlib
import html
import json
import os
import posixpath
import re
import stat
import sys
import unicodedata
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import unquote

SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schemas"


# --------------------------------------------------------------------------
# Findings
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    message: str
    severity: str = "error"  # "error" or "warning"

    def sort_key(self) -> tuple:
        return (self.path, self.line, self.rule, self.message, self.severity)

    def format(self) -> str:
        prefix = "warning: " if self.severity == "warning" else ""
        return (f"{shown_path(self.path)}:{self.line}: [{self.rule}] "
                f"{prefix}{safe_text(self.message, None)}")

    def to_dict(self) -> dict:
        out = asdict(self)
        out["path"] = shown_path(self.path)
        out["message"] = safe_text(self.message, None)
        return out


REDACTED = "(redacted)"


def shown_path(path: str) -> str:
    """A finding's path for output: as is (escaped), unless it matches a privacy pattern
    (private_name, the one check for every emitted value); then only its folder, if that
    is clean, and (redacted) for the rest."""
    if not private_name(path):
        return safe_text(path)
    folder = path.rsplit("/", 1)[0] if "/" in path else ""
    return (safe_text(folder) + "/" if folder and not private_name(folder) else "") + REDACTED


def shown_arg(path) -> str:
    """A command-line path for a message: as given (escaped) when private_name finds
    nothing in it, else only its last part after '.../' ((redacted) when that matches
    too), so a home folder such as /Users/<name> is never echoed."""
    path = os.fspath(path)
    if not private_name(path):
        return safe_text(path)
    base = os.path.basename(os.path.normpath(path))
    return ".../" + (safe_text(base) if base and not private_name(base) else REDACTED)


_UNSAFE_CATEGORIES = ("Cc", "Cf", "Cs", "Zl", "Zp")

MAX_FILE_BYTES = 1024 * 1024  # 1 MiB: larger files are reported and never read in full
MAX_LINE_CHARS = 20000  # longer lines are reported and skipped by every regex pass
# Overlap of the pieces a long line is scanned in (scan_privacy(windows=True)); longer
# than any bounded pattern match (a 31-label hostname is the longest).
WINDOW_OVERLAP = 4096


def safe_text(text: str, limit: int | None = 200) -> str:
    """Render text (a file name, usually) safely for a terminal or a JSON reader:
    control, format, surrogate and line-separator characters become \\uXXXX escapes
    (so undecodable file name bytes show up as \\udcXX), and it is cut to limit chars."""
    out = []
    for c in str(text):
        if unicodedata.category(c) in _UNSAFE_CATEGORIES:
            out.append(f"\\u{ord(c):04x}" if ord(c) <= 0xFFFF else f"\\U{ord(c):08x}")
        else:
            out.append(c)
    rendered = "".join(out)
    if limit is not None and len(rendered) > limit:
        rendered = rendered[: limit - 3] + "..."
    return rendered


def sort_findings(findings) -> list[Finding]:
    return sorted(findings, key=Finding.sort_key)


def format_findings(findings) -> str:
    return "\n".join(f.format() for f in sort_findings(findings))


# --------------------------------------------------------------------------
# YAML frontmatter subset
#
# Supported: top-level `key: value` pairs; values are plain, 'single' or
# "double" quoted scalars, inline lists `[a, b]`, or (after a bare `key:`)
# a block list of scalars or of flat mappings. Plain integers become int,
# true/false become bool, null/~ become None; everything else (dates too)
# stays a string. Anything else raises FrontmatterError.
# --------------------------------------------------------------------------

class FrontmatterError(ValueError):
    def __init__(self, line: int, msg: str):
        super().__init__(f"line {line}: {msg}")
        self.line = line
        self.msg = msg


_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(?: +(.*))?$")
_INT_RE = re.compile(r"^[-+]?[0-9]+$")
_UNSUPPORTED_START = tuple("{}&*!|>%@`#,]")
_MAX_INT_DIGITS = 1000  # same limit on every Python version (3.11+ refuses 4300+ digits)


def parse_frontmatter(text: str) -> tuple[dict | None, str, int]:
    """Return (frontmatter, body, body_start_line).

    frontmatter is None when the text does not start with a `---` line.
    Line numbers are 1-based and refer to the original file.
    """
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if lines[0].rstrip() != "---":
        return None, text, 1
    for end in range(1, len(lines)):
        if lines[end].rstrip() == "---":
            break
    else:
        raise FrontmatterError(1, "frontmatter opened with '---' but has no closing '---'")
    data = _parse_mapping_block(lines[1:end], 2)
    return data, "\n".join(lines[end + 1:]), end + 2


def _skip(raw: str) -> bool:
    s = raw.strip()
    return not s or s.startswith("#")


def _indent(raw: str, ln: int) -> int:
    stripped = raw.lstrip(" ")
    if stripped.startswith("\t"):
        raise FrontmatterError(ln, "tabs are not allowed for indentation")
    return len(raw) - len(stripped)


def _is_item(body: str) -> bool:
    return body == "-" or body.startswith("- ")


def _split_key(body: str, ln: int) -> tuple[str, str]:
    m = _KEY_RE.match(body)
    if not m:
        raise FrontmatterError(ln, "expected 'key: value'")
    return m.group(1), (m.group(2) or "").strip()


def _parse_mapping_block(lines: list[str], first: int) -> dict:
    data: dict[str, Any] = {}
    pending = None  # key written as `key:` that may own a block list
    i = 0
    while i < len(lines):
        raw, ln = lines[i].rstrip(), first + i
        if _skip(raw):
            i += 1
            continue
        indent = _indent(raw, ln)
        body = raw[indent:]
        if _is_item(body):
            if pending is None:
                raise FrontmatterError(ln, "list item without a bare 'key:' line above it")
            data[pending], i = _parse_block_list(lines, i, first)
            pending = None
            continue
        if indent:
            raise FrontmatterError(ln, "unexpected indentation")
        key, rest = _split_key(body, ln)
        if key in data:
            raise FrontmatterError(ln, "duplicate key")
        data[key] = _parse_value(rest, ln) if rest else None
        pending = None if rest else key
        i += 1
    return data


def _parse_block_list(lines: list[str], i: int, first: int) -> tuple[list, int]:
    items: list = []
    dash = key_col = None
    current: dict | None = None
    while i < len(lines):
        raw, ln = lines[i].rstrip(), first + i
        if _skip(raw):
            i += 1
            continue
        indent = _indent(raw, ln)
        body = raw[indent:]
        item = _is_item(body)
        if dash is None:
            dash = indent
        if item and indent == dash:
            content = body[1:].lstrip(" ")
            if not content:
                raise FrontmatterError(ln, "empty list item")
            if _KEY_RE.match(content):
                key_col = indent + len(body) - len(content)
                current = {}
                _set_map_value(current, *_split_key(content, ln), ln)
                items.append(current)
            else:
                current = None
                items.append(_parse_value(content, ln, allow_list=False))
        elif current is not None and not item and indent == key_col:
            _set_map_value(current, *_split_key(body, ln), ln)
        elif indent == 0 and not item:
            break
        else:
            raise FrontmatterError(ln, "unsupported nesting or inconsistent indentation")
        i += 1
    return items, i


def _set_map_value(mapping: dict, key: str, rest: str, ln: int) -> None:
    if key in mapping:
        raise FrontmatterError(ln, "duplicate key")
    if not rest:
        raise FrontmatterError(ln, "key has no value (nested blocks are not supported)")
    if rest.startswith("["):
        raise FrontmatterError(
            ln, "lists are not allowed inside a list of mappings (flat values only)"
        )
    mapping[key] = _parse_value(rest, ln, allow_list=False)


def _check_tail(tail: str, ln: int) -> None:
    if tail.strip() and not re.match(r"\s+#", tail):
        raise FrontmatterError(ln, "unexpected text after value")


def _parse_value(s: str, ln: int, allow_list: bool = True) -> Any:
    if s.startswith('"'):
        i = 1
        while i < len(s) and s[i] != '"':
            i += 2 if s[i] == "\\" else 1
        if i >= len(s):
            raise FrontmatterError(ln, "unterminated double-quoted string")
        try:
            value = json.loads(s[: i + 1])
        except json.JSONDecodeError:
            raise FrontmatterError(ln, "unsupported escape in double-quoted string") from None
        _check_tail(s[i + 1:], ln)
        return value
    if s.startswith("'"):
        i = 1
        while i < len(s):
            if s[i] == "'":
                if s[i + 1:i + 2] == "'":
                    i += 2
                    continue
                break
            i += 1
        else:
            raise FrontmatterError(ln, "unterminated single-quoted string")
        _check_tail(s[i + 1:], ln)
        return s[1:i].replace("''", "'")
    if s.startswith("["):
        if not allow_list:
            raise FrontmatterError(ln, "nested lists are not supported")
        return _parse_inline_list(s, ln)
    if s.startswith(_UNSUPPORTED_START) or _is_item(s):
        raise FrontmatterError(ln, "unsupported YAML syntax")
    return _parse_plain(s, ln)


def _parse_plain(s: str, ln: int) -> Any:
    m = re.search(r"\s#", s)
    if m:
        s = s[: m.start()]
    s = s.strip()
    if ": " in s or s.endswith(":"):
        raise FrontmatterError(ln, "plain value contains ': ' or ends with ':'; quote it")
    if s in ("null", "Null", "NULL", "~"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if _INT_RE.match(s):
        if len(s) > _MAX_INT_DIGITS:
            raise FrontmatterError(ln, f"integer has more than {_MAX_INT_DIGITS} digits")
        try:
            return int(s)
        except ValueError:
            raise FrontmatterError(ln, "integer is too long to parse") from None
    return s


def _parse_inline_list(s: str, ln: int) -> list:
    parts, start, quote, i = [], 1, None, 1
    while i < len(s):
        c = s[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 2
                continue
            if c == quote:
                if quote == "'" and s[i + 1:i + 2] == "'":
                    i += 2
                    continue
                quote = None
        elif c in "\"'" and not s[start:i].strip():
            quote = c
        elif c in "[{":
            raise FrontmatterError(ln, "nested collections are not supported")
        elif c == ",":
            parts.append(s[start:i])
            start = i + 1
        elif c == "]":
            parts.append(s[start:i])
            break
        i += 1
    else:
        raise FrontmatterError(ln, "unterminated inline list")
    _check_tail(s[i + 1:], ln)
    if len(parts) == 1 and not parts[0].strip():
        return []
    out = []
    for p in parts:
        p = p.strip()
        if not p:
            raise FrontmatterError(ln, "empty item in inline list")
        out.append(_parse_value(p, ln, allow_list=False))
    return out


# --------------------------------------------------------------------------
# Minimal JSON Schema validator
#
# Supports exactly: type, required, properties, pattern, enum,
# additionalProperties, items, oneOf, minLength, minItems, const and
# $ref to "#/$defs/<name>". Unknown keywords raise ValueError so a schema
# change can never be silently ignored.
# --------------------------------------------------------------------------

_SUPPORTED = {"type", "required", "properties", "pattern", "enum", "additionalProperties",
              "items", "oneOf", "minLength", "minItems", "const", "$ref"}
_ANNOTATIONS = {"$schema", "$id", "$defs", "title", "description", "$comment"}


class StrictJSONError(ValueError):
    """Valid-looking JSON that is still refused: duplicate member names, NaN, Infinity."""


def _unique_members(pairs: list) -> dict:
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise StrictJSONError("duplicate object member name")
        out[key] = value
    return out


def _reject_constant(_name: str):
    raise StrictJSONError("NaN and Infinity are not valid JSON")


MAX_JSON_DEPTH = 64  # nesting limit for operations and config JSON, on every Python version
_JSON_TOKEN_RE = re.compile(r'"(?:[^"\\]|\\.)*"|[\[\]{}]', re.DOTALL)


def _json_depth_ok(text: str) -> bool:
    """False when arrays and objects nest deeper than MAX_JSON_DEPTH (strings skipped).
    Checked before parsing, so the result never depends on the json module's recursion."""
    depth = 0
    for m in _JSON_TOKEN_RE.finditer(text):
        tok = m.group()
        if tok in "[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                return False
        elif tok in "]}":
            depth -= 1
    return True


def _strict_json_loads(text: str) -> Any:
    """json.loads that refuses duplicate member names at any depth, NaN/Infinity, and
    nesting deeper than MAX_JSON_DEPTH."""
    if not _json_depth_ok(text):
        raise StrictJSONError(f"nested deeper than {MAX_JSON_DEPTH} levels")
    return json.loads(text, object_pairs_hook=_unique_members, parse_constant=_reject_constant)


def load_schema(name: str) -> dict:
    with open(SCHEMA_DIR / f"{name}.schema.json", encoding="utf-8") as f:
        return json.load(f)


def _type_ok(value: Any, t: str) -> bool:
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    expected = {"string": str, "boolean": bool, "object": dict, "array": list, "null": type(None)}
    if t not in expected:
        raise ValueError(f"unsupported schema type {t!r}")
    return isinstance(value, expected[t])


def _type_name(value: Any) -> str:
    for t in ("null", "boolean", "integer", "number", "string", "array", "object"):
        if _type_ok(value, t):
            return t
    return type(value).__name__


@lru_cache(maxsize=None)
def _schema_regex(pattern: str) -> re.Pattern:
    """Compile a schema pattern the way JSON Schema means it: ASCII classes, and a
    final `$` that matches only at the very end (Python's `$` also matches before
    a trailing newline)."""
    trailing_backslashes = len(pattern[:-1]) - len(pattern[:-1].rstrip("\\"))
    if pattern.endswith("$") and trailing_backslashes % 2 == 0:
        pattern = pattern[:-1] + r"\Z"
    return re.compile(pattern, re.ASCII)


def _same(a: Any, b: Any) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def validate_schema(
    instance: Any, schema: dict, defs: dict | None = None, path: str = "$"
) -> list[str]:
    """Return a list of error strings (empty when valid)."""
    if defs is None:
        defs = schema.get("$defs", {})
    unknown = set(schema) - _SUPPORTED - _ANNOTATIONS
    if unknown:
        raise ValueError(f"unsupported schema keyword(s): {', '.join(sorted(unknown))}")
    errors: list[str] = []

    if "$ref" in schema:
        ref = schema["$ref"]
        prefix = "#/$defs/"
        if not ref.startswith(prefix) or ref[len(prefix):] not in defs:
            raise ValueError(f"unresolvable $ref {ref!r}")
        errors += validate_schema(instance, defs[ref[len(prefix):]], defs, path)

    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_type_ok(instance, t) for t in types):
            return errors + [f"{path}: expected {' or '.join(types)}, got {_type_name(instance)}"]

    if "const" in schema and not _same(instance, schema["const"]):
        errors.append(f"{path}: must be {json.dumps(schema['const'])}")
    if "enum" in schema and not any(_same(instance, e) for e in schema["enum"]):
        errors.append(f"{path}: must be one of {', '.join(json.dumps(e) for e in schema['enum'])}")

    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: must be at least {schema['minLength']} character(s)")
        if "pattern" in schema and not _schema_regex(schema["pattern"]).search(instance):
            errors.append(f"{path}: does not match pattern {schema['pattern']}")

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: must have at least {schema['minItems']} item(s)")
        if "items" in schema:
            for i, item in enumerate(instance):
                errors += validate_schema(item, schema["items"], defs, f"{path}[{i}]")

    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                errors.append(f"{path}: missing required property '{key}'")
        props = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        # Input-supplied property names are never echoed: only their position.
        for position, key in enumerate(instance, 1):
            if key in props:
                errors += validate_schema(instance[key], props[key], defs, f"{path}.{key}")
            elif extra is False:
                errors.append(f"{path}: unexpected property #{position}")
            elif isinstance(extra, dict):
                errors += validate_schema(
                    instance[key], extra, defs, f"{path}.<property #{position}>"
                )

    if "oneOf" in schema:
        results = [validate_schema(instance, s, defs, path) for s in schema["oneOf"]]
        matches = sum(1 for r in results if not r)
        if matches > 1:
            errors.append(f"{path}: matches more than one allowed shape")
        elif matches == 0:
            errors.append(f"{path}: does not match any allowed shape")
            errors += min(results, key=len)  # closest branch explains why

    return errors


# --------------------------------------------------------------------------
# Privacy patterns
#
# One table, reused by later tools. Regexes are assembled from fragments so
# this source file contains no literal that a repo-wide secret scan would hit.
# --------------------------------------------------------------------------

class PrivacyPattern(NamedTuple):
    name: str
    regex: Any  # a compiled re.Pattern, or any object with a compatible search(line)
    description: str


_DOT = r"\."
_AT = "@"
_OCTET = r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"
_HEX4 = r"[0-9a-f]{1,4}"
# Four-part numbers right after these whole words are versions, not addresses
# ("ver" followed by a four-part number is exempt; "server" followed by one is not)...
_NOT_AFTER_VERSION_WORD = "".join(
    r"(?<!(?<![A-Za-z])(?i:" + word + r"))"
    for word in ("v", "v ", "version ", "release ", "build ", "ver ", "rev ")
)
# ...unless the number starts in a private, loopback, link-local, CGNAT or unspecified
# range (10/8, 172.16/12, 192.168/16, 127/8, 169.254/16, 100.64/10, 0/8): those are
# flagged even after a version word.
_PRIVATE_IPV4_START = r"(?=" + "|".join([
    "10" + _DOT,
    "172" + _DOT + r"(?:1[6-9]|2[0-9]|3[01])" + _DOT,
    "192" + _DOT + "168" + _DOT,
    "127" + _DOT,
    "169" + _DOT + "254" + _DOT,
    "100" + _DOT + r"(?:6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])" + _DOT,
    "0" + _DOT,
]) + ")"
# A two-group compressed form ("x::y") only counts when the first group looks like a
# real prefix (2xxx, 3xxx, fcxx to ffxx), so dead::beef, a::b and 1::2 are not addresses.
_IPV6_PREFIX = r"(?:[23][0-9a-f]{3}|f[c-f][0-9a-f]{2})"
_IPV6_FORMS = "|".join([
    _HEX4 + r"(?::" + _HEX4 + r"){7}",  # full form
    _HEX4 + r"(?::" + _HEX4 + r"){1,6}::(?:" + _HEX4 + r"(?::" + _HEX4 + r"){0,5})?",
    _HEX4 + r"::" + _HEX4 + r"(?::" + _HEX4 + r"){1,5}",  # one group left, 2+ right
    _IPV6_PREFIX + r"::" + _HEX4,  # fe80::1 style
    r"::" + _HEX4 + r"(?::" + _HEX4 + r"){1,6}",  # ::-prefixed with 2+ groups
    r"::1",
])
# Right after a `label:` or `label=` whose last four characters include a letter that
# is not a hex digit (mac:, hw_addr=, addr:), so an address glued to its label is still
# found while a run of hex groups (ab:cd:ef:...) is not split into a false match.
_AFTER_LABEL = "(?:" + "|".join(
    r"(?<=[G-Zg-z_]" + r"[A-Za-z0-9_]" * k + r"[:=])" for k in range(4)
) + ")"
# Home folders whose account segment is a placeholder rather than a real account name.
# Only a whole segment counts: it must end at a slash, quote, space, closing bracket,
# comma, semicolon, colon or the end (trailing emphasis underscores allowed), so
# user_john and alex.jones are names.
_HOME_PLACEHOLDER = (
    r"(?i:user|you|name|example|username|me|alex|sam)_*(?=[/\\\"'`\s)\]>,;:]|$)"
)
_HOME_NAME = r"(?!" + _HOME_PLACEHOLDER + r")[A-Za-z0-9][A-Za-z0-9._-]{0,63}"
_HTTP_VERBS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
# /home/<name>/<more> must start a token: start of line, or after whitespace, a quote,
# a backtick, "=", ":" or a "(" that does not follow "]" (so not a Markdown link
# target); and not right after an HTTP verb ("GET /home/feed/7" is a web route).
_LINUX_HOME_START = (
    r"(?:^|(?<=[\s\"'`=:])|(?<=\()(?<!\]\())"
    + "".join(r"(?<!\b" + verb + r"\s)" for verb in _HTTP_VERBS)
)
_B64 = r"[A-Za-z0-9+/]"
_TAILNET = "ts" + _DOT + "net"
_PRIVATE_SUFFIX = (
    r"(?:" + _TAILNET + r"|localdomain|local|lan|internal|intranet|corp|home" + _DOT + r"arpa)"
)
# A hostname ends at a character that is not a word character, hyphen or "(";
# a dot only ends it when no word character follows. So `settings.local.json` is a
# file name and `threading.local()` is code, not hosts.
_HOST_END = r"(?![\w(-]|" + _DOT + r"\w)"
_KEY_WORDS = (
    r"(?i:password|passwd|secret|client[_-]?secret|api[_-]?key|access[_-]?key"
    r"|auth[_-]?token|access[_-]?token|token)"
)
# Values that are clearly not secrets: <placeholders>, ***, redacted, none, null.
_PLACEHOLDER = r"(?!(?i:<|\*{3}|redacted\b|none\b|null\b|changeme\b))"
_VALUE_CHAR = r"""[^\s"'<]"""
# A key counts as assigned a secret when it is followed by
#   `= value` (6+ chars), or `: "quoted value"` (6 to 256 chars), or
#   `: value` of 8+ chars with a digit and a letter within its first 256 chars.
# So "Password: stored in the password manager" and "Token: rotated yesterday" are prose.
# Every repeat is bounded, so each keyword costs at most a few hundred steps.
_SECRET_VALUE = (
    r"(?:\s*=\s*[\"']?" + _PLACEHOLDER + _VALUE_CHAR + r"{6}"
    + r"|\s*:\s*[\"']" + _PLACEHOLDER + _VALUE_CHAR + r"{6,256}[\"']"
    + r"|\s*:\s*" + _PLACEHOLDER + r"(?=" + _VALUE_CHAR + r"{0,255}[0-9])(?=" + _VALUE_CHAR
    + r"{0,255}[A-Za-z])" + _VALUE_CHAR + r"{8})"
)
_B64URL = r"[A-Za-z0-9_-]"
# A CommonMark email autolink <local@domain>. The domain may be a single label
# (<local@host>), which the plain email pattern below would miss. The local part must
# start with a letter or digit: '<!', '<?' and '</' always start HTML instead.
_AUTOLINK_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_EMAIL_LOCAL = r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]"
EMAIL_AUTOLINK = (
    r"<[A-Za-z0-9]" + _EMAIL_LOCAL + "*" + _AT + _AUTOLINK_LABEL
    + r"(?:" + _DOT + _AUTOLINK_LABEL + r")*>"
)
# The privacy pattern takes any CommonMark local part, punctuation first included
# (<+x@host>, <.x@host>); only the HTML masking above keeps the letter-or-digit rule.
_EMAIL_AUTOLINK_ANY = (
    "<" + _EMAIL_LOCAL + "+" + _AT + _AUTOLINK_LABEL + r"(?:" + _DOT + _AUTOLINK_LABEL + r")*>"
)


class _UrlCredentials:
    """Finds scheme://user:password@ in linear time: locate each "://" first, then
    check for a scheme of at most 32 chars before it and a user:password of at most
    256 chars each after it. The user may be empty (scheme://:password@host)."""

    pattern = "scheme://user:password@"
    _scheme = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,31}\Z")
    _userinfo = re.compile(r"[^\s/:" + _AT + r"]{0,256}:[^\s/" + _AT + r"]{1,256}" + _AT)

    def search(self, line: str) -> bool:
        i = line.find("://")
        while i != -1:
            if self._scheme.search(line, max(0, i - 32), i) and self._userinfo.match(line, i + 3):
                return True
            i = line.find("://", i + 1)
        return False

PRIVACY_PATTERNS: tuple[PrivacyPattern, ...] = (
    PrivacyPattern(
        "ipv4-address",
        re.compile(
            r"(?<![0-9.])(?:" + _PRIVATE_IPV4_START + "|" + _NOT_AFTER_VERSION_WORD + ")"
            + _OCTET + r"(?:" + _DOT + _OCTET + r"){3}"
            + r"(?![0-9]|" + _DOT + r"[0-9])"
        ),
        "IPv4 address literal",
    ),
    PrivacyPattern(
        "ipv6-address",
        re.compile(
            r"(?:(?<![0-9a-z:])|" + _AFTER_LABEL + r")(?:" + _IPV6_FORMS + r")(?![0-9a-z:])",
            re.IGNORECASE,
        ),
        "IPv6 address literal (full, compressed with 2+ groups, or the ::1 loopback)",
    ),
    PrivacyPattern(
        "mac-address",
        re.compile(
            r"(?:(?<![0-9a-z:-])|" + _AFTER_LABEL + r")"
            + r"[0-9a-f]{2}([:-])[0-9a-f]{2}(?:\1[0-9a-f]{2}){4}(?![0-9a-z:-])",
            re.IGNORECASE,
        ),
        "MAC address",
    ),
    PrivacyPattern(
        "private-hostname",
        re.compile(
            r"(?<![0-9a-z.-])[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:" + _DOT
            + r"[a-z0-9-]{1,63}){0,30}"
            + _DOT + _PRIVATE_SUFFIX + _HOST_END,
            re.IGNORECASE,
        ),
        "tailnet or internal hostname",
    ),
    PrivacyPattern(
        "email-address",
        re.compile(
            r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+" + _AT + r"[A-Za-z0-9-]{1,63}(?:" + _DOT
            + r"[A-Za-z0-9-]{1,63}){0,30}" + _DOT + r"[A-Za-z]{2,63}\b"
            + r"|" + _EMAIL_AUTOLINK_ANY
        ),
        "email address (also any <local@domain> email autolink)",
    ),
    PrivacyPattern(
        "url-credentials",
        _UrlCredentials(),
        "user name and password inside a URL",
    ),
    PrivacyPattern(
        "private-key",
        re.compile("-----" + "BEGIN" + r" (?:[A-Z0-9]{1,32} ){0,8}" + "PRIVATE" + " KEY" + "-----"),
        "PEM private key block",
    ),
    PrivacyPattern(
        "pgp-private-key",
        re.compile("-----" + "BEGIN" + " PGP " + "PRIVATE" + " KEY" + " BLOCK-----"),
        "PGP private key block",
    ),
    PrivacyPattern(
        "github-token",
        re.compile(
            r"\b(?:" + "gh" + r"[pousr]" + "_" + r"[A-Za-z0-9]{20}|"
            + "github" + "_pat_" + r"[A-Za-z0-9_]{20})"
        ),
        "GitHub token",
    ),
    PrivacyPattern(
        "api-key",
        re.compile(r"(?<![A-Za-z0-9_-])" + "s" + "k-" + r"[A-Za-z0-9_-]{20}"),
        "secret API key with an sk- style prefix",
    ),
    PrivacyPattern(
        "stripe-style-key",
        re.compile(r"(?<![A-Za-z0-9_])" + "[sr]" + "k_" + r"(?:live|test)_[A-Za-z0-9]{10}"),
        "live or test secret key with an sk_live_ / sk_test_ style prefix",
    ),
    PrivacyPattern(
        "google-api-key",
        re.compile(r"(?<![A-Za-z0-9_-])" + "AI" + "za" + r"[0-9A-Za-z_-]{35}"),
        "Google API key",
    ),
    PrivacyPattern(
        "jwt",
        re.compile(
            r"(?<![A-Za-z0-9_-])" + "ey" + "J" + _B64URL + r"{8,}" + _DOT + _B64URL + r"{8,}"
            + _DOT + _B64URL + r"{8,}"
        ),
        "JSON Web Token",
    ),
    PrivacyPattern(
        "aws-access-key",
        re.compile(r"\b(?:" + "AK" + "IA|" + "AS" + r"IA)[0-9A-Z]{16}\b"),
        "AWS access key id",
    ),
    PrivacyPattern(
        "slack-token",
        re.compile(r"\b" + "xo" + r"x[abposr]-[A-Za-z0-9-]{10}"),
        "Slack token",
    ),
    PrivacyPattern(
        "bearer-token",
        re.compile(r"\bbearer\s+[A-Za-z0-9._~+/=-]{20}", re.IGNORECASE),
        "bearer token",
    ),
    PrivacyPattern(
        "home-path",
        re.compile(
            # macOS /Users/<name> (case-sensitive; lowercase /users is a web route),
            # Windows C:\\Users\\<name> (either slash), Linux /home/<name>/<more>.
            r"(?<![A-Za-z0-9])(?:/Users/|[A-Za-z]:[\\/](?i:users)[\\/])" + _HOME_NAME
            + r"|" + _LINUX_HOME_START + r"/home/" + _HOME_NAME + r"/[A-Za-z0-9._~-]"
        ),
        "home folder path that names a user account",
    ),
    PrivacyPattern(
        "tailscale-key",
        re.compile(r"(?<![A-Za-z0-9])" + "ts" + "key-" + r"[A-Za-z0-9_-]{10}"),
        "Tailscale auth or API key",
    ),
    PrivacyPattern(
        "basic-auth",
        # The credentials need a digit, +, /, = or an inner capital, as base64 has,
        # so "Authorization: Basic authentication" is prose.
        re.compile(
            r"(?<![A-Za-z0-9])(?i:authorization)[\s\"':=]{1,8}(?i:basic)\s{1,8}"
            + _B64 + r"(?=" + _B64 + r"{0,254}[0-9+/=A-Z])" + _B64 + r"{7}"
        ),
        "HTTP Basic credentials after Authorization",
    ),
    PrivacyPattern(
        "secret-assignment",
        # Matches DB_PASSWORD=..., api_key: a1b2c3d4e5, and JSON "password": "...".
        re.compile(
            r"(?<![A-Za-z0-9])" + _KEY_WORDS + r"(?![A-Za-z0-9])[\"']?" + _SECRET_VALUE
        ),
        "password, secret or token assigned a value",
    ),
)


_EMPHASIS_EDGE_RE = re.compile(r"(?<![A-Za-z0-9])_+|_+(?![A-Za-z0-9])")


def _line_pieces(line: str) -> list[str]:
    """line, or for a line longer than MAX_LINE_CHARS, overlapping pieces of it (the
    overlap is longer than any bounded pattern match), so no part is left unscanned."""
    if len(line) <= MAX_LINE_CHARS:
        return [line]
    step = MAX_LINE_CHARS - WINDOW_OVERLAP
    return [line[start:start + MAX_LINE_CHARS]
            for start in range(0, len(line) - WINDOW_OVERLAP, step)]


def scan_privacy(text: str, windows: bool = False) -> list[tuple[int, str]]:
    """Return sorted, unique (line, pattern_name) hits; lines are 1-based.

    Only intake notes and proposals are scanned. Notes in the canonical vault
    folders are intentionally not scanned: they are written by the publisher from
    proposals that were already scanned, and humans may edit them directly.

    A line longer than MAX_LINE_CHARS is skipped (the validator reports it as
    line-too-long, an error) unless windows is set: then it is scanned in overlapping
    pieces. Every caller that uses the result to decide whether a value may be shown or
    written sets windows, so a long value is never passed unscanned.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    hits = set()
    for ln, whole in enumerate(text.split("\n"), 1):
        if len(whole) > MAX_LINE_CHARS and not windows:
            continue  # reported as line-too-long; never run patterns on it
        for line in _line_pieces(whole):
            hits.update((ln, name) for name in _line_hits(line))
    return sorted(hits)


def _line_hits(line: str) -> set[str]:
    # Markdown emphasis (_x_, __x__) would defeat patterns that end at a word
    # boundary, so also scan the line with edge underscores blanked. Inner
    # underscores (DB_PASSWORD, sk_live_) stay.
    variants = [line]
    if "_" in line:
        variants.append(_EMPHASIS_EDGE_RE.sub(" ", line))
    return {pattern.name for pattern in PRIVACY_PATTERNS
            if any(pattern.regex.search(v) for v in variants)}


MAX_NAME_CHARS = 1024  # the longest path the validator accepts (MAX_PATH_BYTES)
# Patterns tried again right after each separator of a name: the key and token ones,
# whose start excludes a preceding '-' or '_' only because those are key characters.
# Addresses, host names, emails and home paths take a separator as part of the match,
# so the whole-name scan already finds them (a suffix would only find false ones).
_TOKEN_PATTERNS = tuple(
    p for p in PRIVACY_PATTERNS
    if isinstance(p.regex, re.Pattern) and p.name not in {
        "ipv4-address", "ipv6-address", "mac-address", "private-hostname", "email-address",
        "home-path"})
_NAME_SEP_RE = re.compile(r"[-_./\\\s|]")
# A MAC address at the start of a name part: unlike the text pattern, it may follow a
# '-' (a dated file name or a prefixed slug) and be followed by any separator.
_NAME_MAC_RE = re.compile(r"[0-9a-f]{2}([:-])[0-9a-f]{2}(?:\1[0-9a-f]{2}){4}(?![0-9a-z])",
                          re.IGNORECASE)


def _any_case(regex):
    return (re.compile(regex.pattern, regex.flags | re.IGNORECASE)
            if isinstance(regex, re.Pattern) else regex)


_ANY_CASE = tuple((p.name, _any_case(p.regex)) for p in PRIVACY_PATTERNS)
_ANY_CASE_TOKENS = tuple((p.name, _any_case(p.regex)) for p in _TOKEN_PATTERNS)


def name_privacy_hits(value: str, any_case: bool = False) -> set[str]:
    """Names of the privacy patterns that match a short value (a file name, path or
    slug) as a whole, or (_TOKEN_PATTERNS, and a MAC address) right after any
    separator ('-', '_', '.', '/', '\\', '|' or whitespace). The second part finds a
    key-shaped value glued to a name, such as a key or a MAC address after the '-' of a
    dated file name, that a pattern needing a token start would miss in the whole
    string. any_case also tries every pattern ignoring case (for a lowercase slug)."""
    hits = {name for _, name in scan_privacy(value, windows=True)}
    if value[-3:].lower() == ".md":  # a host name right before .md is still one
        hits.update(name for _, name in scan_privacy(value[:-3], windows=True))
    if any_case:
        hits.update(name for name, regex in _ANY_CASE if regex.search(value))
    tokens = (_ANY_CASE_TOKENS if any_case
              else tuple((p.name, p.regex) for p in _TOKEN_PATTERNS))
    starts = [0] + [m.end() for m in _NAME_SEP_RE.finditer(value)]
    for start in starts:
        rest = value[start:]
        if _NAME_MAC_RE.match(rest):
            hits.add("mac-address")
        if start:
            hits.update(name for name, regex in tokens if regex.match(rest))
    return hits


def private_name(value) -> bool:
    """True when a value must never be shown or recorded as is: it is not a string, it
    is longer than MAX_NAME_CHARS (never trusted unscanned), or name_privacy_hits finds
    something in it. The one check for every value bound for output, the ledger,
    receipts or an index."""
    if not isinstance(value, str) or len(value) > MAX_NAME_CHARS:
        return True
    return bool(name_privacy_hits(value))


# --------------------------------------------------------------------------
# Shared helpers for file checks
# --------------------------------------------------------------------------

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_SLUG = r"[a-z0-9][a-z0-9-]*"
INTAKE_NAME_RE = re.compile(r"^([0-9]{4}-[0-9]{2}-[0-9]{2})-(" + _UUID + r")-(" + _SLUG + r")\.md$")
PROPOSAL_NAME_RE = re.compile(r"^([0-9]{4}-[0-9]{2}-[0-9]{2})-(" + _SLUG + r")\.md$")
CLAIMS_COLUMNS = (
    "claim", "verification", "source", "learned_on", "true_as_of", "quote", "disposition"
)
VERIFICATION_LEVELS = ("reported_claim", "verified_direct", "contradiction")
# The one fence recognizer (CommonMark): an opening or closing fence is indented 0-3
# spaces. A backtick fence's info string cannot contain a backtick, so
# "```inline``` text" is not a fence. A closing fence is a run of the opening
# character at least as long as the opener, followed only by spaces or tabs.
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}(?=[^`]*$)|~{3,})\s*([^`\s]*)")
_CLOSING_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")
# Not a code decision: the intake ban on code also refuses fence-like lines at any
# indentation. Same shapes as _FENCE_RE, so "~~~ section break ~~~" (a tilde fence with
# an info string, under CommonMark) is banned too.
_FENCE_LIKE_RE = re.compile(r"^\s*(`{3,}(?=[^`]*$)|~{3,})\s*([^`\s]*)")
_HTML_BLOCK_RE = re.compile(r"<[A-Za-z/!?]")
# CommonMark autolinks (<scheme:...> and <local@domain>) are not HTML; they are masked
# before the HTML check. Neither form can hold a space, '<' or '>'. An email autolink
# must start with a letter or digit, so '<!--@x>', '<?x@y>' or '</x@y>', which a
# renderer reads as an HTML block at the start of a line, is never masked. A URI
# autolink holds no ASCII control character (U+0000-U+001F, U+007F DEL), as in
# CommonMark. Every email autolink is also a privacy-email-address hit (EMAIL_AUTOLINK).
_AUTOLINK_RE = re.compile(r"<[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\x00-\x20\x7f<>]*>|"
                          + EMAIL_AUTOLINK)
# Leading indentation plus any blockquote ('>') or list ('-', '*', '+', '1.', '1)')
# markers. A fence shape after such a prefix, or after 4+ spaces, is not a fence this
# validator recognizes, while a renderer may show it as code inside the container.
_CONTAINER_PREFIX = r"^(?:[ \t]*(?:>|[-*+](?=[ \t])|[0-9]{1,9}[.)](?=[ \t])))*[ \t]*"
_CONTAINER_FENCE_RE = re.compile(_CONTAINER_PREFIX + r"(`{3,}(?=[^`]*$)|~{3,})")
_CONTAINER_CLOSE_RE = re.compile(_CONTAINER_PREFIX + r"(`{3,}|~{3,})[ \t]*$")
_CONTAINER_MARKER_RE = re.compile(r"^(?:>|[-*+][ \t]|[0-9]{1,9}[.)][ \t])")
_TABLE_ROW_RE = re.compile(r"^ {0,3}\|")
_LIST_ITEM_RE = re.compile(r"^[ \t]*(?:[-*+]|[0-9]{1,9}[.)])(?:[ \t]|$)")
_HEADING_RE = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
REQUIRED_CLAIM_CELLS = ("claim", "source", "disposition")
_PRIVACY_BY_NAME = {p.name: p for p in PRIVACY_PATTERNS}


def _normalize(text: str) -> str:
    if text.startswith("\ufeff"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _is_calendar_date(value: Any) -> bool:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _is_aware_datetime(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    value = value[:-1] + "+00:00" if value.endswith("Z") else value
    offset = re.search(r"[+-]([0-9]{2}):([0-9]{2})$", value)
    if offset and (int(offset.group(1)) > 23 or int(offset.group(2)) > 59):
        return False
    # Python 3.10 only accepts 3 or 6 fractional digits; normalise to 6 like 3.11+ does.
    value = re.sub(r"\.([0-9]+)", lambda m: "." + (m.group(1) + "000000")[:6], value, count=1)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _key_lines(lines: list[str]) -> dict[str, int]:
    """Map top-level frontmatter keys to their 1-based line numbers."""
    out: dict[str, int] = {}
    if not lines or lines[0].rstrip() != "---":
        return out
    for i in range(1, len(lines)):
        if lines[i].rstrip() == "---":
            break
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*):", lines[i])
        if m:
            out.setdefault(m.group(1), i + 1)
    return out


def _schema_findings(path: str, errors: list[str], key_lines: dict, rule: str) -> list[Finding]:
    """Map "$.key..." errors to the key's line and "$: unexpected property #n" to the
    line of the n-th top-level key."""
    out = []
    ordered = list(key_lines.values())
    for error in errors:
        line = 1
        m = re.match(r"^\$\.([A-Za-z_][A-Za-z0-9_-]*)", error)
        extra = re.match(r"^\$: unexpected property #([0-9]+)$", error)
        if m:
            line = key_lines.get(m.group(1), 1)
        elif extra and int(extra.group(1)) <= len(ordered):
            line = ordered[int(extra.group(1)) - 1]
        out.append(Finding(path, line, rule, error))
    return out


def _is_blank(line: str) -> bool:
    """CommonMark blank line: only spaces and tabs. A no-break or other Unicode space
    is text, never blank and never indentation."""
    return not line.strip(" \t")


def _list_step(in_list: bool, line: str, prev_blank: bool) -> bool:
    """Whether a list may still be open after this non-blank line. A list item opens
    one; only an unindented line after a blank line, or a heading, surely closes it (an
    unindented line right after item text can be a lazy continuation of it)."""
    if _LIST_ITEM_RE.match(line):
        return True
    if line[:1] not in (" ", "\t") and (prev_blank or _HEADING_RE.match(line)):
        return False
    return in_list


def _fence_ranges(lines: list[str]) -> list[tuple[int, int | None]]:
    """(open_index, close_index or None if never closed) per fenced code block.

    Every check that decides what is code goes through this, so they all agree. A fence
    line indented 1 to 3 spaces while a list may be open is not taken as a fence: a
    renderer may put it inside the list item and close it when the item ends. It is
    reported as ambiguous-fence instead (see _ambiguous_fence_findings)."""
    ranges: list[tuple[int, int | None]] = []
    fence, start = None, 0
    in_list, prev_blank = False, True
    for i, line in enumerate(lines):
        if fence is None:
            m = _FENCE_RE.match(line)
            if m and not (in_list and line[:1] == " "):
                fence, start, in_list = m.group(1), i, False
            elif _is_blank(line):
                prev_blank = True
            else:
                in_list, prev_blank = _list_step(in_list, line, prev_blank), False
            continue
        m = _CLOSING_FENCE_RE.match(line)
        if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
            ranges.append((start, i))
            fence, prev_blank = None, False
    if fence is not None:
        ranges.append((start, None))
    return ranges


def _fence_flags(lines: list[str]) -> list[bool]:
    """True for each line of a fenced code block, fences included."""
    flags = [False] * len(lines)
    for start, end in _fence_ranges(lines):
        stop = len(lines) if end is None else end + 1
        flags[start:stop] = [True] * (stop - start)
    return flags


def _fenced_blocks(lines: list[str], offset: int = 1) -> list[tuple[int, str, list[str], bool]]:
    """Return (open_line, info, content_lines, closed) per fenced block.

    offset is the 1-based line number of lines[0]."""
    blocks = []
    for start, end in _fence_ranges(lines):
        info = _FENCE_RE.match(lines[start]).group(2).lower()
        content = lines[start + 1:len(lines) if end is None else end]
        blocks.append((start + offset, info, content, end is not None))
    return blocks


def _fence_like_ranges(lines: list[str]) -> list[tuple[int, int]]:
    """(open, last) 1-based lines of each fence-like block at any indentation (intake
    ban); last is the closing line, or the last line when it is never closed."""
    found, fence, start = [], None, 0
    for i, line in enumerate(lines, 1):
        s = line.strip()
        if fence is not None:
            if s and set(s) == {fence[0]} and len(s) >= len(fence):
                found.append((start, i))
                fence = None
            continue
        m = _FENCE_LIKE_RE.match(line)
        if m:
            fence, start = m.group(1), i
    if fence is not None:
        found.append((start, len(lines)))
    return found


def _ambiguous_fence_findings(path: str, body: str, body_line: int, severity: str,
                              skip=frozenset()) -> list[Finding]:
    """A fence shape that is not a recognized fence: indented 4+ spaces, or after a list
    or blockquote marker. Renderers may show it as code that this validator reads as
    text, so it is rejected rather than guessed at. skip holds file line numbers."""
    lines = body.split("\n")
    return [
        Finding(path, body_line + i, "ambiguous-fence",
                "fence inside a list, blockquote or indented block; use a fence indented at"
                " most 3 spaces outside any list or quote", severity)
        for i, (line, fenced) in enumerate(zip(lines, _fence_flags(lines), strict=True))
        if not fenced and body_line + i not in skip and _CONTAINER_FENCE_RE.match(line)
    ]


_ATX_RE = re.compile(r"^ {0,3}(#{1,6})(?=[ \t]|$)(.*)$")
_ATX_CLOSING_RE = re.compile(r"^(.*?)(?:(?:^|[ \t]+)#+)?$")
_SETEXT_RE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
# One or more blockquote or list markers at the start of a line, each after any
# indentation (so a nested '>   > ' quote counts as two), and the spaces after them.
_CONTAINER_HEADING_RE = re.compile(
    r"^(?:[ \t]*(?:>|(?:[-*+]|[0-9]{1,9}[.)])(?=[ \t]|$)))+[ \t]*")
# CommonMark backslash escapes (ASCII punctuation) and entity or numeric references.
_INLINE_ESCAPE_RE = re.compile(
    r"\\([!-/:-@\[-`{-~])|&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});")


def heading_text(title: str) -> str:
    """A heading title as a renderer shows it: backslash escapes and entity references
    (&amp;, &#38;, &#x26;) decoded, whitespace runs collapsed to one space."""
    def decode(m: re.Match) -> str:
        return m.group(1) if m.group(1) is not None else html.unescape(m.group())
    return " ".join(_INLINE_ESCAPE_RE.sub(decode, title).split())


# Link syntax in a heading: [text](destination), [text][label], <autolink>; the text is
# what a reader sees.
_HEADING_LINK_RE = re.compile(r"\]\((?:[^()]|\([^()]*\))*\)|\]\[[^\]]*\]|[\[\]<>]")


def heading_key(title: str) -> str:
    """The key two headings must not share: heading_text without link syntax (a link
    or autolink counts as its text) and without emphasis or code markers ('*', '_',
    '`', '~'), case-folded, so 'Claims &amp; Provenance', 'Claims \\& Provenance',
    '*claims* & provenance' and '[Claims & Provenance](guide)' are all one heading."""
    text = _HEADING_LINK_RE.sub("", heading_text(title))
    return " ".join(re.sub(r"[*_`~]", "", text).casefold().split())


def atx_heading(line: str) -> tuple[int, str] | None:
    """(level, title) of a CommonMark ATX heading line, else None: up to 3 spaces, 1 to
    6 '#', then a space, a tab or the end; an optional closing run of '#' after a space
    or tab is not part of the title (so '## Operations ##' is 'Operations' and
    '## Operations#' is 'Operations#')."""
    m = _ATX_RE.match(line)
    if not m:
        return None
    rest = m.group(2).strip(" \t")
    return len(m.group(1)), _ATX_CLOSING_RE.match(rest).group(1).strip(" \t")


def _heading_shape_findings(path: str, body: str, body_line: int) -> list[Finding]:
    """Headings a renderer shows that the section parser would not split on: Setext
    headings (text underlined with '=' or '-') and headings of any level inside a list
    item or blockquote (an indented line after a list item counts as inside it). They
    are rejected, never guessed at."""
    lines = body.split("\n")
    code = _code_lines(lines)
    findings = []
    in_list, prev_blank = False, True
    contents: list[str | None] = []  # each line inside its containers (None: code)
    for i, line in enumerate(lines):
        if code[i]:
            in_list, prev_blank = False, False
            contents.append(None)
            continue
        m = _CONTAINER_HEADING_RE.match(line)
        expanded = line.expandtabs(4)
        indent = len(expanded) - len(expanded.lstrip(" "))
        if m:
            content = line[m.end():]  # after quote or list markers
        elif in_list and indent >= 1 and not _is_blank(line):
            # A continuation line of a list item: any indentation may put it inside the
            # item (two columns do after '- '), so it is read as the item's content.
            content = line.lstrip(" \t")
        else:
            content = None  # an ordinary line
        if _is_blank(line):
            prev_blank = True
        else:
            in_list, prev_blank = _list_step(in_list, line, prev_blank), False
        contents.append(content)
        prev = lines[i - 1] if i else ""
        if (_SETEXT_RE.match(line) and i and not code[i - 1] and not _is_blank(prev)
                and atx_heading(prev) is None):
            findings.append(Finding(path, body_line + i, "setext-heading",
                                    "a line of '=' or '-' under text is a heading; use"
                                    " '## ' headings (or a blank line before a rule)"))
            continue
        if content is None:
            continue
        # An underline inside a container needs text right above it in the same kind
        # of container (a quote line, or a list item's text); a line that opens a new
        # list item never underlines the one before.
        before = contents[i - 1] if i else None
        new_item = bool(m) and re.search(r"[-*+]|[0-9][.)]", line[:m.end()]) is not None
        if (not new_item and _SETEXT_RE.match(content) and before is not None
                and not _is_blank(before)
                and atx_heading(before) is None and not _SETEXT_RE.match(before)):
            findings.append(Finding(path, body_line + i, "setext-heading",
                                    "a line of '=' or '-' under text inside a list item or"
                                    " quote is a heading; use '## ' headings"))
            continue
        if atx_heading(content) is not None:
            findings.append(Finding(path, body_line + i, "ambiguous-heading",
                                    "a heading inside a list item or quote; put headings at"
                                    " the start of a line"))
    return findings


def _sections(lines: list[str], offset: int) -> tuple[
    dict[str, tuple[int, list[str]]], list[tuple[int, str]]
]:
    """Split Markdown into level 2 sections at CommonMark ATX headings (see
    atx_heading), ignoring headings inside fences; a level 1 heading ends a section.
    Titles are as rendered (heading_text: escapes and entities decoded), and a heading
    whose heading_key (also ignoring case and emphasis) was seen before is a duplicate.

    Returns ({title: (heading_line, content_lines)}, [(line, duplicate_title)]).
    """
    sections: dict[str, tuple[int, list[str]]] = {}
    duplicates: list[tuple[int, str]] = []
    keys: set[str] = set()
    current = None
    in_fence = _fence_flags(lines)
    for i, line in enumerate(lines):
        ln = i + offset
        heading = None if in_fence[i] else atx_heading(line)
        if heading is not None and heading[0] <= 2:
            current = None
            if heading[0] == 2:
                title, key = heading_text(heading[1]), heading_key(heading[1])
                if key in keys:
                    duplicates.append((ln, title))
                else:
                    keys.add(key)
                    sections[title] = (ln, [])
                    current = title
            continue
        if current is not None:
            sections[current][1].append(line)
    return sections, duplicates


def _table_cells(row: str) -> list[str]:
    s = row.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip() for c in re.split(r"(?<!\\)\|", s)]


def _html_findings(path: str, body: str, body_line: int, severity: str) -> list[Finding]:
    """Hidden markup outside code in a note body. Raw HTML ('<' plus a letter, '/', '!'
    or '?' anywhere on a line: a comment, <style>, <script>, <details>, ...; also after a
    list or blockquote marker or mid-line) and Obsidian '%%' comments can hide headings,
    claims or an operations block from a reader while text tools still see them. One
    HTML finding per line: html-comment for '<!--' or a stray '-->' (the end of a
    comment this validator did not see open), html-block for anything else; and
    obsidian-comment for '%%'.

    `Code spans` and autolinks are masked first (_mask_spans: left to right, links
    after a real '[' opener). A span, a link's text or its title may continue on the
    next line of a paragraph, so after a line with an unmatched backtick run or an
    ambiguous link the rest of that paragraph is checked without masking code spans."""
    lines = body.split("\n")
    findings: list[Finding] = []
    trust_spans = True
    for i, (line, is_code) in enumerate(zip(lines, _code_lines(lines), strict=True)):
        if is_code or _is_blank(line):
            trust_spans = True
            continue
        masked, ambiguous = _mask_markup_line(line) if trust_spans else (line, True)
        trust_spans = trust_spans and not ambiguous and "`" not in masked
        if "%%" in masked:
            findings.append(Finding(path, body_line + i, "obsidian-comment",
                                    "Obsidian %% comments are not allowed here; they hide"
                                    " text from readers", severity))
        masked = _AUTOLINK_RE.sub(lambda m: " " * len(m.group()), masked)
        if "<!--" in masked or "-->" in masked:
            findings.append(Finding(path, body_line + i, "html-comment",
                                    "HTML comments are not allowed here; write the text"
                                    " plainly", severity))
        elif _HTML_BLOCK_RE.search(masked):
            findings.append(Finding(path, body_line + i, "html-block",
                                    "raw HTML is not allowed here; put angle-bracket text in"
                                    " backticks", severity))
    return findings


def _privacy_findings(path: str, text: str, hits=None) -> list[Finding]:
    return [
        Finding(path, ln, f"privacy-{name}",
                f"possible {_PRIVACY_BY_NAME[name].description}; never put this in the vault")
        for ln, name in (scan_privacy(text) if hits is None else hits)
    ]


def _string_values(value: Any):
    """Every string inside a decoded frontmatter value (list items and mapping values too)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _string_values(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _string_values(item)


def _frontmatter_privacy_findings(path: str, data: dict, key_lines: dict, fm_end: int,
                                  raw_hits) -> list[Finding]:
    """Scan every decoded frontmatter string, so quoting escapes such as \\u0040 cannot
    hide a secret. Hits are reported at the key's line; a pattern the raw scan already
    found on that key's lines (the key line and any block list below it) is not repeated."""
    starts = sorted(key_lines.values())
    findings = []
    for key, value in data.items():
        line = key_lines.get(key, 1)
        end = next((start - 1 for start in starts if start > line), fm_end)
        raw = {name for ln, name in raw_hits if line <= ln <= end}
        decoded = {name for text in _string_values(value) for _, name in scan_privacy(text)}
        findings += [
            Finding(path, line, f"privacy-{name}",
                    f"possible {_PRIVACY_BY_NAME[name].description} in a decoded frontmatter"
                    " value; never put this in the vault")
            for name in sorted(decoded - raw)
        ]
    return findings


def _flag(name: str) -> int:
    return getattr(os, name, 0)


_READ_FLAGS = os.O_RDONLY | _flag("O_NOFOLLOW") | _flag("O_CLOEXEC") | _flag("O_NONBLOCK") | _flag(
    "O_BINARY"
)
_DIR_FLAGS = os.O_RDONLY | _flag("O_DIRECTORY") | _flag("O_NOFOLLOW") | _flag("O_CLOEXEC")
# Where O_NOFOLLOW or dir_fd is missing (Windows), each component is lstat-checked
# first and the file is opened by name; that leaves a small race the open cannot close.
DIR_FD_WALK = (hasattr(os, "O_NOFOLLOW") and {os.open, os.stat} <= os.supports_dir_fd
               and os.scandir in os.supports_fd)


def _split_root(path: str) -> tuple[str, str]:
    """(parent, name) of a folder argument. Trailing separators and "/." are dropped so
    the folder itself is always the last component, the one opened with O_NOFOLLOW. A
    path made only of "." and ".." is taken from the (physical) working folder, and
    leading ".." segments (such as "../vault") are left to the system, which resolves
    them from the physical working folder too; a ".." after a folder name is refused
    (ValueError), since the folder it names lexically and the one the system would
    open can differ when a symlink is on the way."""
    seps = "/" + os.sep + (os.altsep or "")
    trimmed = path
    while True:
        trimmed = trimmed.rstrip(seps) or trimmed[:1]
        head, tail = os.path.split(trimmed)
        if tail == "." and head:
            trimmed = head
            continue
        break
    segments = [s for s in re.split(r"[\\/]", trimmed) if s]
    named = [i for i, s in enumerate(segments) if s not in (".", "..")]
    if segments and not named:
        head, tail = os.path.split(os.path.abspath(trimmed))
    elif named and ".." in segments[named[0]:]:
        raise ValueError("'..' after a folder name in a folder argument")
    if not tail or tail in (".", ".."):
        raise ValueError("not a folder name")
    return head or os.curdir, tail


def open_root_fd(path) -> tuple[int, str]:
    """Open a folder argument as a pinned root: (O_DIRECTORY|O_NOFOLLOW descriptor,
    normalized path). The parent is opened first and the folder relative to it with
    O_NOFOLLOW, and the descriptor must be the very folder a preliminary lstat saw
    (st_dev, st_ino), so a folder swapped for a symlink at any point is refused. Raises
    OSError (ELOOP for a symlink, EINVAL for a refused path). Needs DIR_FD_WALK."""
    try:
        head, tail = _split_root(os.fspath(path))
    except ValueError:
        raise OSError(errno.EINVAL, "folder argument refused") from None
    norm = os.path.join(head, tail)
    before = os.lstat(norm)
    if stat.S_ISLNK(before.st_mode):
        raise OSError(errno.ELOOP, "folder is a symlink")
    parent = os.open(head, os.O_RDONLY | _flag("O_DIRECTORY") | _flag("O_CLOEXEC"))
    try:
        fd = os.open(tail, _DIR_FLAGS, dir_fd=parent)
    finally:
        os.close(parent)
    after = os.fstat(fd)
    if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
        os.close(fd)
        raise OSError(errno.ELOOP, "folder changed while it was opened")
    return fd, norm


class VaultRoot:
    """A vault root opened once. With DIR_FD_WALK, fd is an O_DIRECTORY|O_NOFOLLOW
    descriptor and every later lookup, listing and read goes through it, so the root
    path is never opened again and a root swapped for a symlink midway is not followed.
    Without it (Windows) fd is None and paths below root are lstat-checked by name.
    Raises OSError when the root cannot be opened (a symlink gives ELOOP, or ENOTDIR on
    Linux). Use it as a context manager, or call close()."""

    def __init__(self, path):
        self.path = os.fspath(path)
        self.fd: int | None = None
        if DIR_FD_WALK:
            self.fd, self.path = open_root_fd(self.path)
        self._examples: bool | None = None
        # Only the publisher's dry run overlays planned file bytes. Reads, path
        # checks and directory walks must agree about the same simulated vault.
        self.preview: dict[str, bytes] | None = None
        # Only the publisher's audit cache sets this: every read, path check and
        # listing below the root is then recorded as (kind, key, result); see _record.
        self.reads: list | None = None

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def __enter__(self) -> VaultRoot:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def examples(self) -> bool:
        if self._examples is None:
            self._examples = _examples_layout(self)
        return self._examples


def _root_path(root) -> str:
    return root.path if isinstance(root, VaultRoot) else os.fspath(root)


def open_dir_nofollow(root, parts: list[str]) -> int:
    """Open each folder name in parts below root with O_NOFOLLOW through directory file
    descriptors, and return the last folder's descriptor (a new one; the caller closes
    it). root is a VaultRoot, whose descriptor is used and never reopened, or a path,
    opened with O_DIRECTORY|O_NOFOLLOW. A symlink on the way, root included, raises
    OSError (ELOOP, or ENOTDIR on some systems). Needs DIR_FD_WALK."""
    parts = list(parts)
    if isinstance(root, VaultRoot) and root.fd is not None:
        if not parts:
            return os.dup(root.fd)
        dir_fd = os.open(parts.pop(0), _DIR_FLAGS, dir_fd=root.fd)
    else:
        dir_fd = open_root_fd(_root_path(root))[0]
    try:
        for part in parts:
            next_fd = os.open(part, _DIR_FLAGS, dir_fd=dir_fd)
            os.close(dir_fd)
            dir_fd = next_fd
    except BaseException:
        os.close(dir_fd)
        raise
    return dir_fd


def _open_nofollow(path, root=None) -> int:
    """Open a regular file for reading without following any symlink.

    With root, path is vault-relative and every component below root is opened with
    O_NOFOLLOW through directory file descriptors, so a folder swapped for a symlink
    after the walk is refused, not followed. Without root only the final component is
    protected. Raises OSError, or _NotRegular for anything but a regular file."""
    full = os.fspath(path) if root is None else os.path.join(_root_path(root), *path.split("/"))
    if not hasattr(os, "O_NOFOLLOW"):
        if root is not None and _vault_path_state(root, path) != "file":
            raise _NotRegular
        if not stat.S_ISREG(os.lstat(full).st_mode):
            raise _NotRegular
        fd = os.open(full, _READ_FLAGS)
    elif root is not None and DIR_FD_WALK:
        parts = path.split("/")
        dir_fd = open_dir_nofollow(root, parts[:-1])
        try:
            fd = os.open(parts[-1], _READ_FLAGS, dir_fd=dir_fd)
        finally:
            os.close(dir_fd)
    else:
        fd = os.open(full, _READ_FLAGS)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise _NotRegular
    except BaseException:
        os.close(fd)
        raise
    return fd


class _NotRegular(Exception):
    pass


def _record(root, kind: str, key, value):
    """value, after noting (kind, key, value) in root.reads when it is set: the
    publisher's audit cache learns everything a check looked at below the root, so it
    can tell when a cached result still holds. Reads, path checks and listings below
    a VaultRoot all pass through here."""
    if isinstance(root, VaultRoot) and root.reads is not None:
        root.reads.append((kind, key, value))
    return value


def _read_nofollow(path, root=None) -> tuple[bytes | None, str | None]:
    """(data, None), or (None, problem) with problem one of 'symlink', 'not-regular',
    'too-large' or the OSError class name. Reads at most MAX_FILE_BYTES + 1 bytes."""
    return _record(root, "read", path, _read_nofollow_at(path, root))


def _read_nofollow_at(path, root=None) -> tuple[bytes | None, str | None]:
    if isinstance(root, VaultRoot) and root.preview and path in root.preview:
        data = root.preview[path]
        return (data, None) if len(data) <= MAX_FILE_BYTES else (None, "too-large")
    try:
        fd = _open_nofollow(path, root)
    except _NotRegular:
        return None, "not-regular"
    except (OSError, ValueError) as e:
        if isinstance(e, OSError) and e.errno in (errno.ELOOP, errno.EMLINK):
            return None, "symlink"
        if root is not None and _vault_path_state(root, path) == "symlink":
            return None, "symlink"
        return None, type(e).__name__
    try:
        chunks, total = [], 0
        while total <= MAX_FILE_BYTES:
            chunk = os.read(fd, min(1 << 16, MAX_FILE_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
    except OSError as e:
        return None, type(e).__name__
    finally:
        os.close(fd)
    if total > MAX_FILE_BYTES:
        return None, "too-large"
    return b"".join(chunks), None


def _read_text_nofollow(path, shown: str, root=None) -> tuple[str | None, list[Finding]]:
    """(text, []) or (None, [finding]): a symlink, a non-regular file, a file that cannot
    be read, one larger than MAX_FILE_BYTES or one that is not UTF-8 is never checked."""
    data, problem = _read_nofollow(path, root)
    if problem == "symlink":
        return None, [Finding(shown, 1, "symlink",
                              "symlinks are not allowed in a vault; not followed")]
    if problem == "not-regular":
        return None, [Finding(shown, 1, "file-error", "not a regular file; not read")]
    if problem == "too-large":
        return None, [Finding(shown, 1, "file-too-large",
                              f"file is larger than {MAX_FILE_BYTES} bytes; not checked")]
    if problem is not None:
        return None, [Finding(shown, 1, "file-error", f"file could not be read ({problem})")]
    try:
        return data.decode("utf-8"), []
    except UnicodeDecodeError:
        return None, [Finding(shown, 1, "encoding", "file is not valid UTF-8")]


def _long_line_findings(path: str, text: str) -> list[Finding]:
    return [
        Finding(path, ln, "line-too-long",
                f"line is longer than {MAX_LINE_CHARS} characters; not scanned")
        for ln, line in enumerate(_normalize(text).split("\n"), 1)
        if len(line) > MAX_LINE_CHARS
    ]


def _parse_or_report(path: str, text: str, findings: list[Finding]) -> tuple[dict | None, str, int]:
    try:
        data, body, body_line = parse_frontmatter(text)
    except FrontmatterError as e:
        findings.append(Finding(path, e.line, "frontmatter", e.msg))
        return None, "", 1
    if data is None:
        findings.append(Finding(
            path, 1, "frontmatter", "missing YAML frontmatter (file must start with '---')"
        ))
    return data, body, body_line


# --------------------------------------------------------------------------
# Intake notes
# --------------------------------------------------------------------------

def has_intake_text(body: str) -> bool:
    """Whitespace, byte order marks and invisible format controls alone are blank."""
    return any(c.isprintable() and not c.isspace() for c in body)


def validate_intake_file(path, text: str, schema: dict) -> list[Finding]:
    path = str(path)
    findings: list[Finding] = _long_line_findings(path, text)
    lines = _normalize(text).split("\n")

    m = INTAKE_NAME_RE.match(Path(path).name)
    if not m:
        findings.append(Finding(
            path,
            1,
            "intake-filename",
            "filename must be YYYY-MM-DD-<uuid>-<agent>.md (lowercase uuid and agent)",
        ))
    elif not _is_calendar_date(m.group(1)):
        findings.append(Finding(
            path, 1, "invalid-date", "filename date is not a real calendar date"
        ))

    raw_hits = scan_privacy(text)
    findings += _privacy_findings(path, text, raw_hits)
    fence_like = _fence_like_ranges(lines)
    for open_line, _ in fence_like:
        findings.append(Finding(
            path,
            open_line,
            "no-code-blocks",
            "fenced code blocks are not allowed in intake; summarise and cite instead",
        ))

    data, body, body_line = _parse_or_report(path, text, findings)
    if data is None:
        return findings
    key_lines = _key_lines(lines)
    findings += _frontmatter_privacy_findings(path, data, key_lines, body_line - 2, raw_hits)
    findings += _schema_findings(path, validate_schema(data, schema), key_lines, "intake-schema")
    for key in ("source", "scope"):
        value = data.get(key)
        if isinstance(value, str) and value and not value.strip():
            # The schema's ASCII \S accepts a no-break space; Unicode whitespace is blank too.
            findings.append(Finding(path, key_lines.get(key, 1), "intake-schema",
                                    f"$.{key}: must contain a non-whitespace character"))

    value = data.get("date")
    looks_like_date = isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)
    if looks_like_date and not _is_calendar_date(value):
        findings.append(Finding(
            path,
            key_lines.get("date", 1),
            "invalid-date",
            "date is not a real calendar date",
        ))
    if m:
        for key, expected in (
            ("date", m.group(1)), ("event_id", m.group(2)), ("agent", m.group(3))
        ):
            value = data.get(key)
            if isinstance(value, str) and value != expected:
                findings.append(Finding(
                    path,
                    key_lines.get(key, 1),
                    "filename-mismatch",
                    f"{key} does not match the {key} part of the filename",
                ))
    if not has_intake_text(body):
        findings.append(Finding(
            path, min(body_line, len(lines)), "empty-body", "intake note body is empty"
        ))
    findings += _html_findings(path, body, body_line, "warning")
    banned = {ln for start, last in fence_like for ln in range(start, last + 1)}
    findings += _ambiguous_fence_findings(path, body, body_line, "warning", banned)
    return findings


# --------------------------------------------------------------------------
# Proposals
# --------------------------------------------------------------------------

def _path_under(path_key: str, entry: str) -> bool:
    entry = entry.casefold()
    if entry.endswith("/"):
        return path_key.startswith(entry) or path_key == entry.rstrip("/")
    return path_key == entry


def _in_writable_root(path_key: str, entry: str) -> bool:
    """A folder entry ("projects/") allows files below it, never the folder itself;
    a file entry ("Current State.md") allows exactly that file."""
    entry = entry.casefold()
    if entry.endswith("/"):
        return path_key.startswith(entry) and len(path_key) > len(entry)
    return path_key == entry


_WINDOWS_RESERVED_RE = re.compile(r"(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])")
_FORBIDDEN_PATH_CHARS = set('?*"<>|')
MAX_SEGMENT_BYTES = 255
MAX_PATH_BYTES = 1024


def _byte_len(text: str) -> int:
    return len(text.encode("utf-8", "surrogatepass"))  # never raises on lone surrogates


def _path_length_problem(rel: str) -> str | None:
    if _byte_len(rel) > MAX_PATH_BYTES:
        return f"is longer than {MAX_PATH_BYTES} bytes"
    if any(_byte_len(part) > MAX_SEGMENT_BYTES for part in rel.split("/")):
        return f"has a segment longer than {MAX_SEGMENT_BYTES} bytes"
    return None


def _bad_path_char(c: str) -> bool:
    category = unicodedata.category(c)
    return (
        ord(c) < 32 or ord(c) == 127
        or category in ("Cc", "Cf", "Cs", "Zl", "Zp")
        or (category == "Zs" and c != " ")
    )


# Never a valid operation target, with or without a config; a config's deny list can
# only add to this. Folder entries cover everything below them. Matching ignores case.
RESERVED_TARGETS = ("intake/", "_meta/", ".obsidian/", "AGENTS.md", "CLAUDE.md",
                    "START HERE.md", "README.md", "Dashboard.md")
# Agent instruction files are denied at any depth (projects/x/AGENTS.md too): a host
# may later load an applied proposal's file as instructions.
INSTRUCTION_FILES = ("agents.md", "agents.override.md", "claude.md", "claude.local.md",
                     "gemini.md", "skill.md", ".cursorrules", "copilot-instructions.md",
                     ".windsurfrules", "conventions.md")


def _reserved_problem(norm: str, config: dict | None) -> list[tuple[str, str]]:
    key = posixpath.normpath(norm).lstrip("/").casefold()
    deny = tuple(config.get("deny", [])) if config else ()
    if any(_path_under(key, entry) for entry in RESERVED_TARGETS + deny):
        return [("op-denied", "targets a reserved or denied path")]
    if key.rsplit("/", 1)[-1] in INSTRUCTION_FILES:
        return [("op-denied", "targets an agent instruction file")]
    return []


def _op_path_problems(op_path: str, config: dict | None) -> list[tuple[str, str]]:
    norm = op_path.replace("\\", "/")
    parts = norm.split("/")
    reserved = _reserved_problem(norm, config)
    if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
        return [("op-path", "must be vault-relative, not absolute")] + reserved
    if ".." in parts:
        return [("op-path", "must not contain a '..' segment")] + reserved
    if any(part in ("", ".") for part in parts):
        return [("op-path", "must not contain empty or '.' segments")] + reserved
    problems = list(reserved)
    if any(_bad_path_char(c) for c in op_path):
        problems.append((
            "op-path",
            "must not contain control, format, surrogate, line-separator or non-ASCII space"
            " characters",
        ))
    if ":" in norm:
        problems.append(("op-path", "must not contain ':'"))
    forbidden = sorted(_FORBIDDEN_PATH_CHARS & set(norm))
    if forbidden:
        problems.append(("op-path", f"must not contain {' '.join(forbidden)}"))
    if any(_WINDOWS_RESERVED_RE.fullmatch(part.split(".", 1)[0]) for part in parts):
        problems.append(("op-path", "must not use a Windows reserved name such as CON or LPT1"))
    length_problem = _path_length_problem(norm)
    if length_problem:
        problems.append(("op-path", length_problem))
    if any(part != part.rstrip(" .") for part in parts):
        problems.append(("op-path", "segments must not end with a space or a dot"))
    if any(part.startswith(".") for part in parts):
        problems.append(("op-path", "must not target dot-files or dot-folders"))
    if config is not None:
        key = norm.casefold()
        roots = config.get("writable_roots", [])
        if any(r.endswith("/") and key == r.casefold().rstrip("/") for r in roots):
            problems.append(
                ("op-not-writable", "names a writable root folder; target a file in it")
            )
        elif not any(_in_writable_root(key, r) for r in roots):
            problems.append(("op-not-writable", "is outside writable_roots"))
    return problems


def _table_rows(heading_line: int, content: list[str]) -> tuple[
    list[tuple[int, str]], list[int], int | None
]:
    """(rows, stray_lines, open_end) for the one pipe table of a section.

    Rows are lines starting with '|' after at most 3 spaces; the table is the first run
    of them outside fenced code and ends at the first other line. stray_lines are every
    other line outside fenced code that holds a '|': an indented or list or quote
    prefixed row, or a second table, which could spoof or hide the real table.
    open_end is the line right after the table when it is neither blank nor a heading:
    GFM may render that line as one more table row."""
    rows: list[tuple[int, str]] = []
    stray: list[int] = []
    done, open_end = False, None
    for k, (line, in_fence) in enumerate(zip(content, _fence_flags(content), strict=True)):
        if rows and not done and not _TABLE_ROW_RE.match(line):
            if in_fence or not (_is_blank(line) or _HEADING_RE.match(line)):
                open_end = heading_line + 1 + k
        if in_fence:
            done = done or bool(rows)
            continue
        if not done and _TABLE_ROW_RE.match(line):
            rows.append((heading_line + 1 + k, line.strip()))
            continue
        done = done or bool(rows)
        if "|" in line:
            stray.append(heading_line + 1 + k)
    return rows, stray, open_end


def _vault_path_state(root, rel: str) -> str:
    """'symlink', 'missing', 'file', 'dir', 'other', 'blocked' or 'error' for a
    vault-relative path, checking each component without ever following a link: through
    directory descriptors below root (a VaultRoot or a path) with DIR_FD_WALK, by lstat
    of each name otherwise.

    'blocked' means a component before the last exists but is not a folder; 'error'
    means the operating system refused a lookup (permissions, a name that is too long
    or cannot be encoded, a root that cannot be opened). Only a missing component
    (ENOENT) is 'missing'. Never raises."""
    return _record(root, "state", rel, _path_state(root, rel))


def _path_state(root, rel: str) -> str:
    if _path_length_problem(rel) or any(_bad_path_char(c) for c in rel):
        return "error"
    parts = rel.split("/")
    if isinstance(root, VaultRoot) and root.preview:
        if rel in root.preview:
            return "file"
        if any("/".join(parts[:i]) in root.preview for i in range(1, len(parts))):
            return "blocked"
        if any(path.startswith(rel + "/") for path in root.preview):
            return "dir"
    if not DIR_FD_WALK:
        return _path_state_by_name(_root_path(root), parts)
    if isinstance(root, VaultRoot):
        return _path_state_at(root.fd, parts)
    try:
        with VaultRoot(root) as handle:
            return _path_state_at(handle.fd, parts)
    except (OSError, ValueError):
        return "error"


def _mode_state(mode: int) -> str:
    if stat.S_ISREG(mode):
        return "file"
    return "dir" if stat.S_ISDIR(mode) else "other"


def _path_state_at(root_fd: int, parts: list[str]) -> str:
    dir_fd = root_fd
    try:
        for i, part in enumerate(parts):
            try:
                mode = os.stat(part, dir_fd=dir_fd, follow_symlinks=False).st_mode
            except FileNotFoundError:
                return "missing"
            if stat.S_ISLNK(mode):
                return "symlink"
            if i == len(parts) - 1:
                return _mode_state(mode)
            if not stat.S_ISDIR(mode):
                return "blocked"
            try:
                next_fd = os.open(part, _DIR_FLAGS, dir_fd=dir_fd)
            except OSError as e:  # swapped since the stat
                return "symlink" if e.errno in (errno.ELOOP, errno.EMLINK) else "error"
            if dir_fd != root_fd:
                os.close(dir_fd)
            dir_fd = next_fd
    except (OSError, ValueError):
        return "error"
    finally:
        if dir_fd != root_fd:
            os.close(dir_fd)
    return "error"  # no parts


def _path_state_by_name(root: str, parts: list[str]) -> str:
    current = root
    mode = 0
    for i, part in enumerate(parts):
        current = os.path.join(current, part)
        try:
            mode = os.lstat(current).st_mode
        except FileNotFoundError:
            return "missing"
        except (OSError, ValueError):
            return "error"
        if stat.S_ISLNK(mode):
            return "symlink"
        if i < len(parts) - 1 and not stat.S_ISDIR(mode):
            return "blocked"
    return _mode_state(mode)


def _op_fs_problem(vault_root, rel: str) -> tuple[str, str] | None:
    """(rule, message) when an operation path cannot be used on this vault's file system.
    A missing target is fine (create_file makes it)."""
    state = _vault_path_state(vault_root, rel)
    if state == "error":
        return "op-symlink", "could not be checked safely on this file system"
    if state == "symlink":
        return "op-symlink", "passes through a symlink"
    if state == "blocked":
        return "op-path", "has a parent component that exists but is not a folder"
    if state in ("dir", "other"):
        return "op-target-not-file", "exists but is not a regular file"
    if ".." in rel.split("/"):
        return "op-path", "must not contain a '..' segment"
    if DIR_FD_WALK:
        return None  # every existing component was checked below the root, unfollowed
    try:
        target = (Path(_root_path(vault_root)) / rel).resolve()
        inside = target.is_relative_to(Path(_root_path(vault_root)).resolve())
    except (OSError, RuntimeError, ValueError):
        inside = False
    return None if inside else ("op-symlink", "resolves outside the vault")


def _check_claims(path: str, heading_line: int, content: list[str]) -> list[Finding]:
    rows, stray, open_end = _table_rows(heading_line, content)
    wanted = " | ".join(CLAIMS_COLUMNS)
    findings = [Finding(path, ln, "claims-table",
                        "a line with '|' outside the claims table; the section holds exactly"
                        " one table, rows indented at most 3 spaces, no list or quote markers")
                for ln in stray]
    if open_end is not None:
        findings.append(Finding(path, open_end, "claims-table",
                                "the claims table must be followed by a blank line or a"
                                " heading; this line could render as another table row"))
    if not rows:
        return findings + [Finding(
            path, heading_line, "claims-table", f"section needs a table with columns: {wanted}"
        )]
    header_line, header = rows[0]
    if tuple(c.lower() for c in _table_cells(header)) != CLAIMS_COLUMNS:
        return findings + [Finding(
            path, header_line, "claims-table", f"table columns must be exactly: {wanted}"
        )]
    separator = _table_cells(rows[1][1]) if len(rows) > 1 else []
    if len(separator) != len(CLAIMS_COLUMNS) or not all(
        re.fullmatch(r":?-+:?", cell) for cell in separator
    ):
        return findings + [Finding(path, header_line, "claims-table",
                                   "table needs a separator row of 7 cells like | --- |")]
    if len(rows) < 3:
        return findings + [Finding(path, header_line, "claims-table", "table has no claim rows")]
    for ln, row in rows[2:]:
        cells = _table_cells(row)
        if len(cells) != len(CLAIMS_COLUMNS):
            findings.append(Finding(
                path,
                ln,
                "claims-table",
                f"row has {len(cells)} cells, expected {len(CLAIMS_COLUMNS)}",
            ))
            continue
        if cells[1].strip("`") not in VERIFICATION_LEVELS:
            findings.append(Finding(
                path,
                ln,
                "claims-table",
                f"verification must be one of {', '.join(VERIFICATION_LEVELS)}",
            ))
        empty = [col for col, cell in zip(CLAIMS_COLUMNS, cells, strict=True) if not cell]
        required = [col for col in empty if col in REQUIRED_CLAIM_CELLS]
        optional = [col for col in empty if col not in REQUIRED_CLAIM_CELLS]
        if required:
            findings.append(Finding(path, ln, "claims-empty-cell",
                                    f"required cell(s) empty: {', '.join(required)}"))
        if optional:
            findings.append(Finding(path, ln, "claims-empty-cell",
                                    f"empty cell(s): {', '.join(optional)}", "warning"))
    return findings


def _decoded_privacy_findings(path: str, open_line: int, body: list[str], ops: list,
                              raw_hits) -> list[Finding]:
    """Scan every decoded JSON string in the operations, so escapes such as \\n, \\t
    or \\u0040 cannot hide a secret. Patterns the raw scan already found inside this
    block are not reported twice."""
    block_end = open_line + len(body) + 1
    raw_names = {name for line, name in raw_hits if open_line <= line <= block_end}
    decoded: set[str] = set()
    for op in ops:
        if isinstance(op, dict):
            for value in op.values():
                if isinstance(value, str):
                    decoded.update(name for _, name in scan_privacy(value))
    return [
        Finding(path, open_line, f"privacy-{name}",
                f"possible {_PRIVACY_BY_NAME[name].description} in a decoded operations"
                " string; never put this in the vault")
        for name in sorted(decoded - raw_names)
    ]


AUTO_APPLY_OPS = ("create_file", "append_under_heading")
OP_KINDS = ("create_file", "replace_once", "append_under_heading")


def _op_target_findings(path: str, line: int, i: int, op: dict, vault_root) -> list[Finding]:
    """create_file must not overwrite; edits need an existing target whose bytes match
    expected_sha256. Only called when the vault root is a real vault."""
    rel = op["path"].replace("\\", "/")
    state = _vault_path_state(vault_root, rel)
    kind = op.get("op")
    if kind == "create_file":
        if state == "file":
            return [Finding(path, line, "create-exists",
                            f"operations[{i}]: create_file target already exists")]
        return []
    if kind not in ("replace_once", "append_under_heading"):
        return []
    if state == "missing":
        return [Finding(path, line, "target-missing", f"operations[{i}]: target does not exist")]
    if state != "file" or not isinstance(op.get("expected_sha256"), str):
        return []  # reported by the path checks or the schema
    data, problem = _read_nofollow(rel, vault_root)
    if problem is not None:
        return [Finding(path, line, "file-error",
                        f"operations[{i}]: target could not be read to check expected_sha256")]
    if hashlib.sha256(data).hexdigest() != op["expected_sha256"]:
        return [Finding(path, line, "expected-hash-mismatch",
                        f"operations[{i}].expected_sha256 does not match the target file")]
    return []


# Matched on the line with tabs expanded to 4-column stops (CommonMark), so a marker
# followed by any mix of tabs and spaces reaching 5+ columns is caught, and '-<tab>x'
# (3 columns) is not.
_MARKER_CODE_RE = re.compile(r"^ *(?:(?:>|[-*+]|[0-9]{1,9}[.)]) *)*"
                             r"(?:>|[-*+]|[0-9]{1,9}[.)]) {5,}\S")


def _list_code_starts(lines: list[str], code: list[bool]) -> list[bool]:
    """True where a line, outside any code, may be an indented code block inside a list
    item or blockquote: a list or quote marker followed by 5+ columns of spaces and
    tabs before the text, or a line indented 6+ columns while a list may be open (after a blank
    line, an empty item or a heading in an item alike). The real threshold is the item's
    content column plus 4; 6 is the lowest it can be, so this errs toward reporting."""
    starts = [False] * len(lines)
    in_list, prev_blank = False, True
    for k, line in enumerate(lines):
        if code[k]:
            in_list, prev_blank = False, False
            continue
        if _is_blank(line):
            prev_blank = True
            continue
        expanded = line.expandtabs(4)
        indent = len(expanded) - len(expanded.lstrip(" "))
        starts[k] = (in_list and indent >= 6) or bool(_MARKER_CODE_RE.match(expanded))
        in_list, prev_blank = _list_step(in_list, line, prev_blank), False
    return starts


def _check_operations(path: str, heading_line: int, content: list[str], schema: dict,
                      config: dict | None, vault_root=None, raw_hits=(),
                      auto_apply: bool = False, check_targets: bool = False) -> list[Finding]:
    findings = []
    blocks = _fenced_blocks(content, heading_line + 1)
    for open_line, _, _, closed in blocks:
        if not closed:
            findings.append(Finding(
                path, open_line, "operations-block", "code fence is never closed"
            ))
    for open_line, info, _, _ in blocks:
        if info != "json":
            findings.append(Finding(path, open_line, "operations-block",
                                    "the section holds no fenced block but the one json block"))
    code, fenced = _code_lines(content), _fence_flags(content)
    nested = _list_code_starts(content, code)
    for k, line in enumerate(content):
        if nested[k] or (code[k] and not fenced[k] and line.strip()
                         and not (k and code[k - 1] and not fenced[k - 1])):
            findings.append(Finding(path, heading_line + 1 + k, "operations-block",
                                    "indented code is not allowed here; only the json block"))
    json_blocks = [b for b in blocks if b[1] == "json"]
    if len(json_blocks) != 1:
        findings.append(Finding(
            path,
            heading_line,
            "operations-block",
            f"section needs exactly one ```json block, found {len(json_blocks)}",
        ))
        return findings
    open_line, _, body, closed = json_blocks[0]
    if not closed:
        return findings
    try:
        data = _strict_json_loads("\n".join(body))
    except StrictJSONError as e:
        findings.append(Finding(path, open_line, "operations-json", f"invalid JSON: {e}"))
        return findings
    except json.JSONDecodeError as e:
        findings.append(Finding(
            path,
            open_line + e.lineno,
            "operations-json",
            f"invalid JSON ({type(e).__name__}) at column {e.colno}",
        ))
        return findings
    except (ValueError, RecursionError) as e:
        findings.append(Finding(path, open_line, "operations-json",
                                f"invalid JSON: {type(e).__name__}"))
        return findings
    errors = validate_schema(data, {"$ref": "#/$defs/operations"}, defs=schema.get("$defs", {}))
    findings += [Finding(path, open_line, "operations-schema", error) for error in errors]
    ops = data.get("operations") if isinstance(data, dict) else None
    ops = ops if isinstance(ops, list) else []
    findings += _decoded_privacy_findings(path, open_line, body, ops, raw_hits)
    for i, op in enumerate(ops):
        kind = op.get("op") if isinstance(op, dict) else None
        if auto_apply and kind in OP_KINDS and kind not in AUTO_APPLY_OPS:
            findings.append(Finding(path, open_line, "auto-apply-ineligible",
                                    f"operations[{i}]: auto_apply allows only create_file and"
                                    " append_under_heading"))
        if not (isinstance(op, dict) and isinstance(op.get("path"), str)):
            continue
        problems = _op_path_problems(op["path"], config)
        if vault_root is not None and not any(rule == "op-path" for rule, _ in problems):
            problem = _op_fs_problem(vault_root, op["path"].replace("\\", "/"))
            if problem:
                problems.append(problem)
        for rule, msg in problems:
            findings.append(Finding(
                path, open_line, rule, f"operations[{i}].path {msg}"
            ))
        if check_targets and not problems:
            findings += _op_target_findings(path, open_line, i, op, vault_root)
    return findings


def _provenance_findings(path: str, line: int, i: int, event: dict,
                         vault_root) -> list[Finding]:
    """The cited intake file must hash to source_sha256 and carry the same event_id."""
    data, problem = _read_nofollow(event["intake_path"], vault_root)
    if problem is not None:
        return [Finding(path, line, "source-event-path",
                        f"source_events[{i}].intake_path could not be read safely")]
    findings = []
    expected = event.get("source_sha256")
    if isinstance(expected, str) and hashlib.sha256(data).hexdigest() != expected:
        findings.append(Finding(path, line, "source-hash-mismatch",
                                f"source_events[{i}].source_sha256 does not match the intake"
                                " file"))
    try:
        cited, _, _ = parse_frontmatter(data.decode("utf-8"))
    except (FrontmatterError, UnicodeDecodeError):
        cited = None  # the intake note's own check reports it
    cited_id = cited.get("event_id") if isinstance(cited, dict) else None
    if not isinstance(cited_id, str) or cited_id != event.get("event_id"):
        findings.append(Finding(path, line, "source-event-mismatch",
                                f"source_events[{i}].event_id is not the event_id in the"
                                " cited intake note's frontmatter (missing, unparsable or"
                                " different)"))
    return findings


def _auto_apply_claim_findings(path: str, sections: dict) -> list[Finding]:
    if "Claims & Provenance" not in sections:
        return []
    rows, _, _ = _table_rows(*sections["Claims & Provenance"])
    findings = []
    for ln, row in rows[2:]:  # every rendered row (the table must end cleanly)
        cells = _table_cells(row)
        level = cells[1].strip("`") if len(cells) == len(CLAIMS_COLUMNS) else None
        if level != "verified_direct":
            findings.append(Finding(path, ln, "auto-apply-ineligible",
                                    "auto_apply needs every claim to be verified_direct"))
    return findings


def validate_proposal_file(path, text: str, schema: dict, config: dict | None = None,
                           vault_root=None) -> list[Finding]:
    """Validate a proposal. config is the parsed publisher-config.json (deny list,
    writable roots); vault_root (a path or VaultRoot) enables the file system checks.
    Whenever a vault root is given without a config, the policy is resolved from that
    vault as a vault run does: its config, or config-missing and nothing writable
    unless it is an examples folder. A path root is opened once for this call."""
    if vault_root is None or isinstance(vault_root, VaultRoot):
        return _validate_proposal(str(path), text, schema, config, vault_root)
    try:
        handle = VaultRoot(vault_root)
    except OSError:
        return [Finding(".", 1, "unreadable", "the vault folder could not be opened safely;"
                        " its files and config were not checked")] + _validate_proposal(
            str(path), text, schema, config or _fail_closed(), None)
    with handle:
        return _validate_proposal(str(path), text, schema, config, handle)


def _validate_proposal(path: str, text: str, schema: dict, config: dict | None,
                       vault_root: VaultRoot | None) -> list[Finding]:
    findings: list[Finding] = _long_line_findings(path, text)
    if vault_root is not None and config is None:
        config, found = load_config(vault_root)
        config, missing = _missing_config(vault_root, config)
        findings += found + missing
    lines = _normalize(text).split("\n")

    m = PROPOSAL_NAME_RE.match(Path(path).name)
    if not m:
        findings.append(Finding(
            path, 1, "proposal-filename", "filename must be YYYY-MM-DD-<proposal_id>.md"
        ))
    elif not _is_calendar_date(m.group(1)):
        findings.append(Finding(
            path, 1, "invalid-date", "filename date is not a real calendar date"
        ))
    raw_hits = scan_privacy(text)
    findings += _privacy_findings(path, text, raw_hits)

    data, body, body_line = _parse_or_report(path, text, findings)
    if data is None:
        return findings
    key_lines = _key_lines(lines)
    findings += _frontmatter_privacy_findings(path, data, key_lines, body_line - 2, raw_hits)
    findings += _schema_findings(path, validate_schema(data, schema), key_lines, "proposal-schema")

    created = data.get("created_at")
    if isinstance(created, str) and not _is_aware_datetime(created):
        findings.append(Finding(
            path,
            key_lines.get("created_at", 1),
            "invalid-datetime",
            "created_at is not a real ISO 8601 date-time with offset",
        ))
    if m and isinstance(data.get("proposal_id"), str) and data["proposal_id"] != m.group(2):
        findings.append(Finding(
            path,
            key_lines.get("proposal_id", 1),
            "filename-mismatch",
            "proposal_id does not match the proposal_id part of the filename",
        ))

    events = data.get("source_events")
    events_line = key_lines.get("source_events", 1)
    for i, event in enumerate(events if isinstance(events, list) else []):
        intake_path = event.get("intake_path") if isinstance(event, dict) else None
        if (
            not isinstance(intake_path, str)
            or not intake_path.startswith("intake/")
            or ".." in intake_path.split("/")
        ):
            continue
        name_match = INTAKE_NAME_RE.match(intake_path.rsplit("/", 1)[-1])
        event_id = event.get("event_id")
        if name_match and isinstance(event_id, str) and event_id != name_match.group(2):
            findings.append(Finding(
                path,
                events_line,
                "source-event-mismatch",
                f"source_events[{i}].event_id does not match the uuid in its intake_path",
            ))
        state, length_problem = "file", _path_length_problem(intake_path)
        on_disk = False
        if length_problem:
            state = "error"
        elif vault_root is not None:
            if name_match and intake_path == "intake/" + name_match.group(0):
                state = _vault_path_state(vault_root, intake_path)
                on_disk = state == "file"
            else:
                state = "file"  # the schema already reports a malformed intake_path
        if on_disk:
            findings += _provenance_findings(path, events_line, i, event, vault_root)
        if state == "error":
            findings.append(Finding(
                path,
                events_line,
                "source-event-path",
                f"source_events[{i}].intake_path "
                f"{length_problem or 'could not be checked safely'}",
            ))
        elif state == "symlink":
            findings.append(Finding(
                path,
                events_line,
                "symlink",
                f"source_events[{i}].intake_path is a symlink; not followed",
            ))
        elif state != "file":
            findings.append(Finding(
                path,
                events_line,
                "source-event-missing",
                f"source_events[{i}].intake_path not found in vault",
                "warning",
            ))

    body_lines = body.split("\n")
    sections, duplicates = _sections(body_lines, body_line)
    in_fence = _fence_flags(body_lines)
    for i, line in enumerate(body_lines):
        heading = None if in_fence[i] else atx_heading(line)
        if heading is not None and heading[0] == 2 and "](" in heading[1]:
            # A linked section title: the link may hide that it repeats a section (as
            # [Claims & Provenance](...) would). Refused, never parsed for equivalence.
            findings.append(Finding(path, body_line + i, "ambiguous-heading",
                                    "a '## ' section title with a link; write it as plain"
                                    " text"))
    for ln, _ in duplicates:
        findings.append(Finding(
            path, ln, "duplicate-section", "a '## ' section with this title appears again"
        ))
    for title in ("Claims & Provenance", "Operations"):
        if title not in sections:
            findings.append(Finding(
                path, body_line, "missing-section", f"missing required section '## {title}'"
            ))
    if "Claims & Provenance" in sections:
        findings += _check_claims(path, *sections["Claims & Provenance"])
    if data.get("mode") == "review_hold":
        if "Review Holds" not in sections:
            findings.append(Finding(path, body_line, "missing-section",
                                    "mode review_hold requires a '## Review Holds' section"))
        elif not "\n".join(sections["Review Holds"][1]).strip():
            findings.append(Finding(path, sections["Review Holds"][0], "review-holds",
                                    "'## Review Holds' must say what needs human approval"))
    auto_apply = data.get("mode") == "auto_apply"
    if auto_apply:
        findings += _auto_apply_claim_findings(path, sections)
    findings += _html_findings(path, body, body_line, "error")
    findings += _ambiguous_fence_findings(path, body, body_line, "error")
    findings += _heading_shape_findings(path, body, body_line)
    if "Operations" in sections:
        # Live-target checks describe the vault before the edit, so they only apply
        # while the proposal still waits to be applied.
        check_targets = (vault_root is not None and not vault_root.examples
                         and data.get("status") in ("pending", "held"))
        findings += _check_operations(
            path, *sections["Operations"], schema, config, vault_root, raw_hits,
            auto_apply=auto_apply, check_targets=check_targets,
        )
    return findings


# --------------------------------------------------------------------------
# Vault checks
# --------------------------------------------------------------------------

CANONICAL_FOLDERS = ("projects", "people", "meetings", "decisions", "research",
                     "playbooks", "daily-notes", "content-ideas")
NOTE_REQUIRED = ("title", "date", "type", "category")
CONFIG_PATH = "_meta/publisher-config.json"
_SKIP_DIRS = {".git", ".obsidian", ".trash"}  # skipped at the vault root only
_INTAKE_SPECIAL = {"README.md", "RECEIPTS.md"}
# Administrative Markdown under intake/: privacy-scanned, never schema-checked.
_INTAKE_ADMIN = {("README.md",), ("RECEIPTS.md",), ("proposals", "README.md")}
_WIKI_LINK_RE = re.compile(r"!?\[\[([^\[\]\n]+?)\]\]")
_BACKTICK_RUN_RE = re.compile(r"`+")


class VaultWalk(NamedTuple):
    files: list[str]  # regular and special files (never symlinks)
    links: list[str]
    dirs: list[str]
    findings: list[Finding]  # unreadable folders and case conflicts


def _is_intake(part: str) -> bool:
    return part.casefold() == "intake"


def _case_conflicts(prefix: str, names: list[str]) -> list[Finding]:
    findings = []
    groups: dict[str, list[str]] = {}
    for name in names:
        groups.setdefault(name.casefold(), []).append(name)
    for group in groups.values():
        if len(group) > 1:
            findings += [Finding(prefix + name, 1, "case-conflict",
                                 "another entry in this folder differs only by case")
                         for name in sorted(group)]
    if not prefix:
        findings += [Finding(name, 1, "case-conflict", "the inbox folder must be spelled 'intake'")
                     for name in names if _is_intake(name) and name != "intake"]
    return findings


def _entry_kind(entry: os.DirEntry) -> str:
    """'link', 'dir', 'file' (regular), 'other' (pipe, socket, device) or 'error'."""
    try:
        if entry.is_symlink():
            return "link"
        if entry.is_dir(follow_symlinks=False):
            return "dir"
        return "file" if entry.is_file(follow_symlinks=False) else "other"
    except OSError:
        return "error"


def _disk_entries(root: VaultRoot, parts: tuple[str, ...]) -> list[tuple[str, str]]:
    """(name, kind) for each entry of the folder at parts below root, listed through a
    descriptor opened from root's with O_NOFOLLOW at every step (by name on Windows).
    Raises OSError."""
    if root.fd is None:
        with os.scandir(os.path.join(root.path, *parts)) as it:
            return [(e.name, _entry_kind(e)) for e in it]
    fd = open_dir_nofollow(root, list(parts))
    try:
        with os.scandir(fd) as it:
            return [(e.name, _entry_kind(e)) for e in it]
    finally:
        os.close(fd)


def _list_dir(root: VaultRoot, parts: tuple[str, ...]) -> list[tuple[str, str]]:
    """List the real entries plus any files and folders created in this preview."""
    try:
        entries = _list_dir_at(root, parts)
    except (OSError, ValueError) as e:
        _record(root, "list", tuple(parts), (type(e).__name__, getattr(e, "errno", None)))
        raise
    return _record(root, "list", tuple(parts), entries)


def _list_dir_at(root: VaultRoot, parts: tuple[str, ...]) -> list[tuple[str, str]]:
    if not root.preview:
        return _disk_entries(root, parts)
    prefix = "/".join(parts) + "/" if parts else ""
    added = {}
    for path in root.preview:
        if path.startswith(prefix):
            name, slash, _ = path[len(prefix):].partition("/")
            added[name] = "dir" if slash else "file"
    try:
        entries = dict(_disk_entries(root, parts))
    except FileNotFoundError:
        if not added:
            raise
        entries = {}
    return list((entries | added).items())


def _walk_vault(root) -> VaultWalk:
    """Walk the vault (a VaultRoot, or a path opened once here) without following
    symlinks (so broken links and loops are harmless). .git, .obsidian and .trash are
    skipped at the root only. A folder that cannot be listed is an 'unreadable' error,
    and its readable siblings are still walked. Never raises."""
    if not isinstance(root, VaultRoot):
        try:
            with VaultRoot(root) as handle:
                return _walk_vault(handle)
        except OSError:
            return VaultWalk([], [], [], [Finding(".", 1, "unreadable", "folder could not be"
                                                  " read; nothing below it was checked")])
    walk = VaultWalk([], [], [], [])
    stack: list[tuple[tuple[str, ...], str]] = [((), "")]
    while stack:
        parts, prefix = stack.pop()
        try:
            entries = _list_dir(root, parts)
        except (OSError, ValueError):
            walk.findings.append(Finding(prefix.rstrip("/") or ".", 1, "unreadable",
                                         "folder could not be read; nothing below it was checked"))
            continue
        walk.findings.extend(_case_conflicts(prefix, [name for name, _ in entries]))
        for name, kind in entries:
            rel = prefix + name
            if kind == "error":
                walk.findings.append(Finding(rel, 1, "unreadable",
                                             "entry could not be inspected; not checked"))
            elif kind == "link":
                walk.links.append(rel)
            elif kind == "dir":
                if not (not prefix and name in _SKIP_DIRS):
                    walk.dirs.append(rel)
                    stack.append((parts + (name,), rel + "/"))
            else:
                walk.files.append(rel)
    walk.files.sort()
    walk.links.sort()
    walk.dirs.sort()
    return walk


EXAMPLES_MARKER = ".brain-examples"


def is_examples_root(root) -> bool:
    """True only for an explicit examples folder: a regular EXAMPLES_MARKER file at the
    root and nothing else there but a regular folder named exactly 'intake' (no case
    variant), an optional regular README.md and the skipped folders (.git, .obsidian,
    .trash). Any symlink or any other entry means a real vault, which gets every check.
    root is a VaultRoot or a path (opened once here). Never raises."""
    if isinstance(root, VaultRoot):
        return root.examples
    try:
        with VaultRoot(root) as handle:
            return handle.examples
    except OSError:
        return False


def _examples_layout(root: VaultRoot) -> bool:
    try:
        entries = _list_dir(root, ())
    except (OSError, ValueError):
        return False
    seen = set()
    for name, kind in entries:
        if kind == "dir" and name in _SKIP_DIRS:
            continue
        if kind == "dir" and name == "intake" and "intake" not in seen:
            seen.add("intake")
        elif kind == "file" and name in (EXAMPLES_MARKER, "README.md"):
            seen.add(name)
        else:
            return False
    return {"intake", EXAMPLES_MARKER} <= seen


def _missing_config(root, config: dict | None) -> tuple[dict | None, list[Finding]]:
    """Every vault root that is not an examples folder needs the config; without it
    nothing is writable. Examples folders and loose files need none."""
    if config is None and root is not None and not is_examples_root(root):
        return _fail_closed(), [Finding(CONFIG_PATH, 1, "config-missing",
                                        "a vault needs _meta/publisher-config.json; nothing is"
                                        " writable without it")]
    return config, []


def _fail_closed() -> dict:
    """The config used when the real one cannot be trusted: nothing is writable."""
    return {"writable_roots": [], "deny": []}


def _first_symlink(root, rel: str) -> str | None:
    """The first component of rel (vault-relative) that is a symlink, if any."""
    parts = rel.split("/")
    for i in range(1, len(parts) + 1):
        prefix = "/".join(parts[:i])
        if _vault_path_state(root, prefix) == "symlink":
            return prefix
    return None


def load_config(root) -> tuple[dict | None, list[Finding]]:
    """Load _meta/publisher-config.json.

    Returns (None, []) only when there is no config at all. A config that exists but
    cannot be trusted (symlinked, unreadable, not UTF-8, invalid JSON, not an object,
    or with bad writable_roots/deny) fails closed: nothing is writable. root is a
    VaultRoot or a path (opened once here).
    """
    if not isinstance(root, VaultRoot):
        try:
            with VaultRoot(root) as handle:
                return load_config(handle)
        except OSError:
            return _fail_closed(), [Finding(CONFIG_PATH, 1, "config-json",
                                            "the vault folder could not be opened safely")]
    state = _vault_path_state(root, CONFIG_PATH)
    if state == "missing":
        return None, []
    if state in ("blocked", "error"):
        return _fail_closed(), [Finding(
            CONFIG_PATH, 1, "config-json",
            "config path is blocked (a folder on the way is not a folder) or could not be"
            " checked",
        )]
    if state == "symlink":
        link = _first_symlink(root, CONFIG_PATH) or CONFIG_PATH
        return _fail_closed(), [Finding(
            link, 1, "symlink", "symlinks are not allowed in a vault; not followed"
        )]
    if state != "file":
        return _fail_closed(), [Finding(
            CONFIG_PATH, 1, "config-json", "config is not a readable regular file"
        )]
    data, problem = _read_nofollow(CONFIG_PATH, root)
    if problem == "symlink":
        return _fail_closed(), [Finding(
            CONFIG_PATH, 1, "symlink", "symlinks are not allowed in a vault; not followed"
        )]
    if problem == "too-large":
        return _fail_closed(), [Finding(CONFIG_PATH, 1, "file-too-large",
                                        f"config is larger than {MAX_FILE_BYTES} bytes")]
    if problem is not None:
        return _fail_closed(), [Finding(
            CONFIG_PATH, 1, "config-json", "config is not a readable regular file"
        )]
    try:
        text = data.decode("utf-8")
        long_lines = _long_line_findings(CONFIG_PATH, text)
        if long_lines:
            return _fail_closed(), long_lines
        config = _strict_json_loads(text)
    except StrictJSONError as e:
        return _fail_closed(), [Finding(CONFIG_PATH, 1, "config-json", f"invalid JSON: {e}")]
    except json.JSONDecodeError as e:
        return _fail_closed(), [Finding(
            CONFIG_PATH, e.lineno, "config-json",
            f"invalid JSON ({type(e).__name__}) at column {e.colno}"
        )]
    except (OSError, ValueError, RecursionError) as e:  # ValueError covers UnicodeDecodeError
        return _fail_closed(), [Finding(
            CONFIG_PATH, 1, "config-json", f"config could not be read: {type(e).__name__}"
        )]
    if not isinstance(config, dict):
        return _fail_closed(), [
            Finding(CONFIG_PATH, 1, "config-json", "config must be a JSON object")
        ]
    problems = []
    if "writable_roots" not in config:
        problems.append("missing 'writable_roots' (use [] to allow nothing)")
    for key in ("writable_roots", "deny"):
        value = config.get(key, [])
        if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
            problems.append(f"'{key}' must be a list of non-empty strings")
    if problems:
        return _fail_closed(), [
            Finding(CONFIG_PATH, 1, "config-json", problem) for problem in problems
        ]
    return config, []


def _mask_inline_code(line: str) -> str:
    """Blank out `code spans` in linear time.

    A span opens with a run of N backticks and closes at the next run of exactly N.
    A backtick after an odd number of backslashes is escaped (CommonMark): it is literal
    text, blanked here, and only the rest of its run can open a span. Inside a span a
    backslash is literal, so it never changes how a closing run is counted."""
    if "`" not in line:
        return line
    runs = [(m.start(), m.end()) for m in _BACKTICK_RUN_RE.finditer(line)]
    by_length: dict[int, list[int]] = {}
    for index, (start, end) in enumerate(runs):
        by_length.setdefault(end - start, []).append(index)
    pointer = dict.fromkeys(by_length, 0)
    chars = list(line)
    i = 0
    while i < len(runs):
        start, end = runs[i]
        slashes = 0
        while start - slashes > 0 and line[start - slashes - 1] == "\\":
            slashes += 1  # each backslash is counted once: only one run follows it
        if slashes % 2:
            chars[start] = " "  # escaped: a literal backtick, never an opener
            start += 1
        length = end - start
        same = by_length.get(length, [])
        p = pointer.get(length, 0)
        while p < len(same) and same[p] <= i:
            p += 1
        if length:
            pointer[length] = p
        if not length or p == len(same):
            i += 1
            continue
        close = same[p]
        chars[start:runs[close][1]] = " " * (runs[close][1] - start)
        i = close + 1
    return "".join(chars)


_CELL_PIPE_RE = re.compile(r"(?<!\\)\|")


_ASCII_PUNCT = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")


def _link_tail_end(line: str, i: int) -> int | None:
    """The index after the ')' that closes the link destination and optional title
    starting at line[i] (right after '](') as CommonMark reads them: a '<...>'
    destination, or one with backslash escapes, balanced parentheses (at most 32 deep)
    and no space or ASCII control character (DEL included), then whitespace and a
    "...", '...' or (...) title. None when there is no such ')', and
    when anything is not plain CommonMark: a title right after the destination with no
    whitespace before it, or an unescaped '(' in a (...) title."""
    n = len(line)
    j = i
    while j < n and line[j] in " \t":
        j += 1
    if j < n and line[j] == "<":
        j += 1
        while j < n and line[j] not in "<>":
            j += 2 if line[j] == "\\" else 1
        if j >= n or line[j] != ">":
            return None
        j += 1
    else:
        depth = 0
        while j < n and not (line[j] in " \t\x7f" or ord(line[j]) < 32):  # ASCII controls
            if line[j] == "\\" and line[j + 1:j + 2] in _ASCII_PUNCT:
                j += 2  # only ASCII punctuation is escaped; '\ ' still ends the destination
                continue
            if line[j] == "(":
                depth += 1
                if depth > 32:
                    return None  # cmark and markdown-it read no link past 32 levels
            elif line[j] == ")":
                if not depth:
                    break
                depth -= 1
            j += 1
        if depth:
            return None
    gap = j
    while j < n and line[j] in " \t":
        j += 1
    if j < n and line[j] in "\"'(":
        if j == gap:
            return None  # a title must be separated from the destination
        close = ")" if line[j] == "(" else line[j]
        j += 1
        while j < n and line[j] != close:
            if close == ")" and line[j] == "(":
                return None  # not a (...) title, so not a link
            j += 2 if line[j] == "\\" else 1
        j += 1
        while j < n and line[j] in " \t":
            j += 1
    return j + 1 if j < n and line[j] == ")" else None


def _mask_spans(line: str) -> tuple[str, bool]:
    """Code spans blanked, read left to right as CommonMark reads them: whichever comes
    first wins. A backtick run (not escaped) opens a span that closes at the next run of
    exactly its length; a '](' after an unescaped '[' on this line starts a link
    destination and title (_link_tail_end), whose backticks open nothing. Returns
    (masked, ambiguous). ambiguous is True when a '](' has no '[' before it on this line
    (the link text may have started on an earlier line) or its destination or title does
    not close on this line (it may go on in the next one): the rest of the line from
    that '](' is then left as it is, unmasked, so nothing in it can be hidden. The same
    goes for a link or autolink inside link text (CommonMark has no nested links, so the
    outer '[...]' is not a link): fail closed rather than guess which one wins. An
    autolink outside link text is skipped whole (its backticks open nothing)."""
    if "`" not in line and "](" not in line:
        return line, False
    runs = [(m.start(), m.end()) for m in _BACKTICK_RUN_RE.finditer(line)]
    starts = [start for start, _ in runs]
    by_length: dict[int, list[int]] = {}
    for index, (start, end) in enumerate(runs):
        by_length.setdefault(end - start, []).append(index)
    chars, openers, i, n = list(line), 0, 0, len(line)
    while i < n:
        c = line[i]
        if c == "\\":
            i += 2  # an escaped character is literal (an escaped backtick opens nothing)
        elif c == "`":
            run = bisect.bisect_right(starts, i) - 1
            end = runs[run][1]
            same = by_length.get(end - i, [])
            k = bisect.bisect_right(same, run)
            if k < len(same):
                close = runs[same[k]][1]
                chars[i:close] = " " * (close - i)
                i = close
            else:
                i = end  # no closing run: literal backticks
        elif c == "<" and (auto := _AUTOLINK_RE.match(line, i)):
            if openers:
                return "".join(chars[:i]) + line[i:], True
            i = auto.end()
        elif c == "[":
            openers += 1
            i += 1
        elif c == "]" and line.startswith("](", i):
            tail = _link_tail_end(line, i + 2) if openers else None
            if tail is None or openers > 1:
                return "".join(chars[:i]) + line[i:], True
            openers -= 1
            i = tail
        else:
            if c == "]" and openers:
                openers -= 1
            i += 1
    return "".join(chars), False


def _mask_markup_line(line: str) -> tuple[str, bool]:
    """_mask_spans for the hidden-markup checks. A line with '|' may be a table row
    (GFM splits cells before reading code spans, so each cell is masked on its own) or
    prose (a list item, say, where '|' is plain text): it is masked both ways and only
    what both readings mask stays masked. Returns (masked, ambiguous) as _mask_spans
    does."""
    whole, ambiguous = _mask_spans(line)
    if "|" not in line:
        return whole, ambiguous
    out, start = [], 0
    for m in [*_CELL_PIPE_RE.finditer(line), None]:
        cell, more = _mask_spans(line[start:m.start() if m else len(line)])
        out.append(cell + ("|" if m else ""))
        ambiguous = ambiguous or more
        if m:
            start = m.end()
    cells = "".join(out)
    return "".join(a if a == b else c for a, b, c in zip(whole, cells, line,
                                                         strict=True)), ambiguous


def _code_lines(lines: list[str]) -> list[bool]:
    """Flag lines that are code: fenced blocks (see _fence_ranges), indented (4+
    spaces) code blocks that start after a blank line outside a list, and a fence inside
    a list item or blockquote (an ambiguous-fence in intake and proposals) up to its
    closing fence or the first unindented line without a list or quote marker."""
    flags: list[bool] = []
    prev_blank, in_list, in_indented = True, False, False
    container = None
    for line, in_fence in zip(lines, _fence_flags(lines), strict=True):
        if in_fence:
            in_indented, prev_blank, container = False, False, None
            flags.append(True)
            continue
        if container is not None:
            m = _CONTAINER_CLOSE_RE.match(line)
            if m and m.group(1)[0] == container[0] and len(m.group(1)) >= len(container):
                container = None
                flags.append(True)
                continue
            if _is_blank(line) or line[:1] in " \t" or _CONTAINER_MARKER_RE.match(line):
                flags.append(True)
                continue
            container = None
        if _is_blank(line):
            flags.append(in_indented)
            prev_blank = True
            continue
        expanded = line.expandtabs(4)
        indent = len(expanded) - len(expanded.lstrip(" "))  # ASCII only (CommonMark)
        if indent >= 4 and (in_indented or (prev_blank and not in_list)):
            in_indented, prev_blank = True, False
            flags.append(True)
            continue
        was_blank, in_indented, prev_blank = prev_blank, False, False
        m = _CONTAINER_FENCE_RE.match(line)
        if m:
            container = m.group(1)
            flags.append(True)
            continue
        in_list = _list_step(in_list, line, was_blank)
        flags.append(False)
    return flags


EXCLUDED_DIRS = frozenset({
    "intake", "raw", "templates", "_setup", "_meta", "output", "drafts",
    "maintenance", "history", "archive",
})
_PRIVACY_STEP = "Run brain_lint_privacy.py separately for privacy findings."


def excluded_directory(part: str) -> bool:
    """Shared boundary for local retrieval and the existing-vault profile."""
    name = unicodedata.normalize("NFKC", part).casefold().strip()
    return name.startswith((".", "_")) or name in EXCLUDED_DIRS


def _excluded(rel: str) -> bool:
    # Generated top-level indexes remain navigable by path, never by basename.
    parts = rel.split("/")[:-1]
    if parts and parts[0] == "_index":
        parts = parts[1:]
    return any(excluded_directory(part) for part in parts)


class _ExistingLinks:
    """Read-only file lookup, independent of the publisher's path and schema checks.

    Index qualified paths and bare names separately. Excluded directories never
    compete with canonical files, even if the referenced file exists.
    """

    def __init__(self, files: list[str]):
        self.paths: dict[str, list[str]] = {}
        self.names: dict[str, list[str]] = {}
        self.outside: set[str] = set()
        for rel in files:
            path = unicodedata.normalize("NFC", rel)
            if _excluded(rel):
                # Distinguish an out-of-scope reference from a completely missing
                # name, without treating the excluded file as a valid destination.
                name = posixpath.basename(path).casefold()
                self.outside.update((name, name.removesuffix(".md")))
                continue
            for key in (path, path[:-3]) if path.casefold().endswith(".md") else (path,):
                self.paths.setdefault(key.casefold(), []).append(key)
                if "/" in path and not path.startswith("_index/"):
                    self.names.setdefault(posixpath.basename(key).casefold(), []).append(key)

    def check(self, rel: str, ln: int, index: int, target: str) -> list[Finding]:
        # No raw link text or candidates in diagnostics: either could contain private data.
        label = f"wiki link #{index} on this line"
        target = unicodedata.normalize("NFC", unquote(target)).replace("\\", "/")
        parent = posixpath.dirname(unicodedata.normalize("NFC", rel))
        local = posixpath.normpath(posixpath.join(parent, target))
        for key, table in ((target, self.paths), (local, self.paths), (target, self.names)):
            matches = table.get(key.casefold(), [])
            if not matches:
                continue
            if len(matches) > 1:
                return [Finding(rel, ln, "ambiguous-link",
                                f"{label} is ambiguous; specify the exact vault-relative path")]
            actual = matches[0] if table is self.paths else posixpath.basename(matches[0])
            if key != actual:
                return [Finding(rel, ln, "link-case",
                                f"{label} differs from the file's capitalization", "warning")]
            return []
        if target.casefold() in self.outside or _excluded(local) and not local.startswith("../"):
            return [Finding(rel, ln, "excluded-link",
                            f"{label} points outside the navigation scope", "warning")]
        return [Finding(rel, ln, "broken-link",
                        f"{label} has no target; check the file path before the display alias")]


def _link_findings(rel: str, text: str, files: set[str] | _ExistingLinks) -> list[Finding]:
    """Every [[target]], [[target|text]] or [[target#heading]] must name a vault file
    (vault-relative, with or without .md). Code blocks and inline code are skipped."""
    findings = []
    lines = _normalize(text).split("\n")
    for ln, (line, is_code) in enumerate(zip(lines, _code_lines(lines), strict=True), 1):
        if is_code or len(line) > MAX_LINE_CHARS:  # long lines are reported elsewhere
            continue
        line = _mask_inline_code(line)
        for index, link in enumerate(_WIKI_LINK_RE.finditer(line), 1):
            target = link.group(1).split("|", 1)[0].split("#", 1)[0].strip().rstrip("\\").strip()
            if isinstance(files, _ExistingLinks):
                if target and (not link.start() or line[link.start() - 1] != "\\"):
                    findings += files.check(rel, ln, index, target)
            elif target and target not in files and target + ".md" not in files:
                findings.append(Finding(
                    rel, ln, "broken-link",
                    f"wiki link #{index} on this line does not resolve to a vault file"
                ))
    return findings


def _note_findings(rel: str, data: dict, key_lines: dict, folder: str) -> list[Finding]:
    findings = []
    for key in NOTE_REQUIRED:
        value = data.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            findings.append(Finding(rel, 1, "note-frontmatter", f"missing required field '{key}'"))
    if data.get("date") is not None and not _is_calendar_date(data["date"]):
        findings.append(Finding(
            rel, key_lines.get("date", 1), "note-date", "date must be a real YYYY-MM-DD date"
        ))
    if data.get("category") is not None and data["category"] != folder:
        findings.append(Finding(rel, key_lines.get("category", 1), "note-category",
                                f"category must match the folder name ({folder})"))
    return findings


def _check_intake_entry(root: VaultRoot, rel: str, sub: list[str], config: dict | None,
                        schemas: dict, events: dict | None = None) -> list[Finding]:
    """Everything under intake/ is looked at: notes, proposals, admin Markdown,
    placeholders, and misplaced files (which are checked as intake notes)."""
    name = sub[-1]
    if name != ".gitkeep" and not name.endswith(".md"):
        return [Finding(rel, 1, "intake-layout",
                        "intake/ only holds Markdown intake notes and proposals; not read",
                        "warning")]
    text, problems = _read_text_nofollow(rel, rel, root)
    if text is None:
        return problems
    if name == ".gitkeep":
        if not text:
            return []
        return ([Finding(rel, 1, "intake-layout", "a .gitkeep placeholder must be empty",
                         "warning")]
                + _long_line_findings(rel, text) + _privacy_findings(rel, text))
    if tuple(sub) in _INTAKE_ADMIN:
        return _long_line_findings(rel, text) + _privacy_findings(rel, text)
    if len(sub) == 1:
        if events is not None:
            try:
                data, _, _ = parse_frontmatter(text)
            except FrontmatterError:
                data = None
            if isinstance(data, dict) and isinstance(data.get("event_id"), str):
                events.setdefault(data["event_id"], []).append(rel)
        return validate_intake_file(rel, text, schemas["intake"])
    if len(sub) == 2 and sub[0] == "proposals":
        return validate_proposal_file(rel, text, schemas["proposal"], config, root)
    return [Finding(rel, 1, "intake-layout",
                    "intake/ may only hold intake notes and proposals/; checked as an intake note",
                    "warning")] + validate_intake_file(rel, text, schemas["intake"])


def _check_vault_file(root: VaultRoot, rel: str, files: set[str] | _ExistingLinks,
                      config: dict | None,
                      schemas: dict, examples: bool, events: dict | None = None) -> list[Finding]:
    parts = rel.split("/")
    if _is_intake(parts[0]):
        return _check_intake_entry(root, rel, parts[1:], config, schemas, events)
    if examples or not rel.endswith(".md"):
        return []  # attachments outside intake/ are ignored
    text, problems = _read_text_nofollow(rel, rel, root)
    if text is None:
        return problems

    findings: list[Finding] = _long_line_findings(rel, text)
    data, parse_failed = None, False
    try:
        data, _, _ = parse_frontmatter(text)
    except FrontmatterError as e:
        message = ("unsupported or malformed frontmatter"
                   if isinstance(files, _ExistingLinks) else e.msg)
        findings.append(Finding(rel, e.line, "frontmatter", message))
        parse_failed = True
    lines = _normalize(text).split("\n")

    if parts[0] == "templates":
        if not parse_failed and (data is None or data.get("type") in (None, "")):
            findings.append(Finding(
                rel, 1, "template-frontmatter", "templates need frontmatter with a 'type' field"
            ))
        return findings  # placeholders and links are allowed in templates

    if parts[0] in CANONICAL_FOLDERS and len(parts) >= 2 and not parse_failed:
        if data is None:
            findings.append(Finding(
                rel,
                1,
                "note-frontmatter",
                f"missing frontmatter ({', '.join(NOTE_REQUIRED)} are required)",
            ))
        else:
            findings += _note_findings(rel, data, _key_lines(lines), parts[0])
    is_index = parts[0] == "_index" and len(parts) == 2
    if is_index and not parse_failed and (data or {}).get("type") != "index":
        findings.append(Finding(rel, 1, "index-type", "index notes need 'type: index'"))
    return findings + _link_findings(rel, text, files)


def _existing_vault(root: VaultRoot) -> list[Finding]:
    """Navigation and note structure only. No inbox, proposal or publisher checks."""
    walk = _walk_vault(root)
    links = _ExistingLinks(walk.files)
    findings = list(walk.findings)
    findings.extend(symlink_finding(path, False) for path in walk.links)
    for rel in walk.files:
        if _excluded(rel) or not rel.endswith(".md"):
            continue
        try:
            findings += _check_vault_file(root, rel, links, None, {}, False)
        except Exception as e:
            findings.append(Finding(rel, 1, "file-error",
                                    f"unexpected {type(e).__name__} while checking this file"))
    return sort_findings(findings)


def validate_vault(root, *, profile: str = "default") -> list[Finding]:
    """Validate a vault (or an examples root holding only intake/). Paths are vault-relative.

    A symlinked vault root is refused exactly as on the command line: one symlink
    finding, nothing read. The root is then opened once (see VaultRoot) and never
    reopened by name: the walk, the config and every read go through that handle."""
    if vault_root_symlink(os.fspath(root)) is not None or os.path.islink(root):
        return [symlink_finding(".", True)]
    try:
        handle = VaultRoot(root)
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.EMLINK) or os.path.islink(root):
            return [symlink_finding(".", True)]
        return [Finding(".", 1, "unreadable",
                        "folder could not be read; nothing below it was checked")]
    with handle:
        if profile == "existing-vault":
            return _existing_vault(handle)
        if profile != "default":
            raise ValueError("unknown validation profile")
        return _validate_vault(handle)


def _validate_vault(root: VaultRoot, check_file=None) -> list[Finding]:
    """Every finding of the vault. check_file, when given, is called in place of
    _check_vault_file with the same arguments (the publisher's audit cache)."""
    check_file = check_file or _check_vault_file
    config, findings = load_config(root)
    config, missing = _missing_config(root, config)
    findings += missing
    schemas = {"intake": load_schema("intake"), "proposal": load_schema("proposal")}
    events: dict[str, list[str]] = {}
    walk = _walk_vault(root)
    findings = [f for f in findings if not (f.rule == "symlink" and f.path in walk.links)]
    findings += walk.findings
    for rel in walk.links:
        findings.append(
            Finding(rel, 1, "symlink", "symlinks are not allowed in a vault; not followed")
        )
    for rel in walk.dirs:
        parts = rel.split("/")
        if _is_intake(parts[0]) and len(parts) > 1 and parts[-1].startswith("."):
            findings.append(Finding(rel, 1, "intake-layout",
                                    "dot-folders do not belong in intake/; their files are"
                                    " checked as misplaced intake notes", "warning"))
    file_set, examples = set(walk.files), root.examples
    for rel in walk.files:
        try:
            findings += check_file(root, rel, file_set, config, schemas, examples, events)
        except Exception as e:  # noqa: BLE001 - one bad file must not abort the run
            findings.append(Finding(rel, 1, "file-error",
                                    f"unexpected {type(e).__name__} while checking this file"))
    for paths in events.values():
        for rel in paths:
            findings += [Finding(rel, 1, "duplicate-event-id",
                                 f"event_id is also used by {shown_path(other)}")
                         for other in sorted(set(paths)) if other != rel]
    return sort_findings(findings)


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------

class UsageError(Exception):
    pass


def _logical_cwd() -> str:
    """The working folder as the shell sees it: $PWD when it names the same folder as
    ".", so a symlinked intake/ entered with cd is still seen as a symlink. Without
    $PWD a symlinked working folder cannot be detected."""
    pwd = os.environ.get("PWD")
    if pwd and os.path.isabs(pwd):
        try:
            if os.path.samefile(pwd, "."):
                return pwd
        except (OSError, ValueError):
            pass
    return os.getcwd()


def _components(path: str) -> list[str]:
    """Every prefix of an absolute path, without normalizing it."""
    drive, rest = os.path.splitdrive(path)
    current = drive + (os.sep if rest.startswith(("/", os.sep)) else "")
    out = []
    for part in re.split(r"[/\\]" if os.sep == "\\" else "/", rest):
        if part:
            current = os.path.join(current, part)
            out.append(current)
    return out


def _symlink_below(start: str, paths: list[str]) -> str | None:
    """The first component of any of paths, at or below start, that is a symlink.
    Components above start (such as /tmp on macOS) are not looked at."""
    for path in paths:
        for prefix in _components(path):
            if os.path.basename(prefix) in (".", ".."):
                continue
            norm = os.path.normpath(prefix)
            if norm != start and not norm.startswith(start.rstrip(os.sep) + os.sep):
                continue
            try:
                if stat.S_ISLNK(os.lstat(prefix).st_mode):
                    return norm
            except (OSError, ValueError):
                return None  # the read below reports it
    return None


def symlink_finding(shown: str, is_root: bool) -> Finding:
    if is_root:
        return Finding(shown, 1, "symlink",
                       "the vault folder is a symlink; not followed. Pass the real folder")
    return Finding(shown, 1, "symlink", "file or folder is a symlink; not followed")


def vault_root_symlink(given: str) -> str | None:
    """The shown path of a symlink at or below a folder argument, checked on the path
    as given and lexically normalized, from the logical working folder ($PWD).
    Folders above the vault root (such as /tmp on macOS) are not looked at. The path is
    relative to the folder ("." for the folder itself), never one above it."""
    cwd = _logical_cwd()
    original = given if os.path.isabs(given) else os.path.join(cwd, given)
    root = os.path.normpath(original)
    link = _symlink_below(root, [original, root])
    if link is None:
        return None
    return os.path.relpath(link, root).replace(os.sep, "/")


def validate_single_file(path) -> list[Finding]:
    """Validate one intake note (parent folder intake/) or proposal (parent folder proposals/).

    The path is normalized lexically ('..' and '.' collapse, nothing is resolved), so
    intake/proposals/../proposals/x.md is checked exactly like intake/proposals/x.md.
    Every component from the vault root down is checked for symlinks, in the path as
    given and as normalized; folders above the vault root are not."""
    given = os.fspath(path)
    cwd = _logical_cwd()
    original = given if os.path.isabs(given) else os.path.join(cwd, given)
    norm = os.path.normpath(original)
    folder, name = os.path.split(norm)
    is_proposal = os.path.basename(folder) == "proposals" and name != "README.md"
    is_intake = _is_intake(os.path.basename(folder)) and name not in _INTAKE_SPECIAL
    if not (is_proposal or is_intake):
        raise UsageError(
            f"{shown_arg(given)}: only intake notes and proposals can be validated alone; "
            "pass the vault folder instead"
        )
    grand = os.path.dirname(folder)
    if is_intake:
        root = grand
    else:
        root = os.path.dirname(grand) if _is_intake(os.path.basename(grand)) else None
    # Findings name the file relative to its vault (intake/x.md, intake/proposals/x.md;
    # proposals/x.md outside one): the folders above, a home folder say, never show.
    shown = os.path.relpath(norm, root or os.path.dirname(folder)).replace(os.sep, "/")
    link = _symlink_below(root or folder, [original, norm])
    if link:  # named like shown: "." for the vault folder itself
        rel_link = os.path.relpath(link, root or os.path.dirname(folder))
        return [symlink_finding(rel_link.replace(os.sep, "/"), link == root)]
    if root is None:
        text, problems = _read_text_nofollow(norm, shown)
        if text is None:
            return problems
        if is_intake:
            return validate_intake_file(shown, text, load_schema("intake"))
        return validate_proposal_file(shown, text, load_schema("proposal"))
    try:
        handle = VaultRoot(root)  # opened once; every later step goes through it
    except OSError:
        return [Finding(shown, 1, "file-error",
                        "the vault folder could not be opened safely; not read")]
    with handle:
        return _single_file_in_root(shown, handle, is_intake)


def _symlink_argument(given: str) -> list[Finding]:
    """The one finding for a path argument that is itself a symlink, named like every
    other finding: an intake note or proposal by its vault-relative path
    (validate_single_file finds the link and reads nothing), a link to a folder as the
    vault folder ("."), anything else by its own name; never by the folders above."""
    try:
        return validate_single_file(given)
    except UsageError:
        pass
    if os.path.isdir(given):
        return [symlink_finding(".", True)]
    return [symlink_finding(os.path.basename(os.path.normpath(given)), False)]


def _single_file_in_root(rel: str, root: VaultRoot, is_intake: bool) -> list[Finding]:
    text, problems = _read_text_nofollow(rel, rel, root)
    if text is None:
        return problems
    if is_intake:
        return validate_intake_file(rel, text, load_schema("intake"))
    config, findings = load_config(root)
    config, missing = _missing_config(root, config)
    return findings + missing + validate_proposal_file(
        rel, text, load_schema("proposal"), config, root
    )


def _emit(text: str, stream) -> None:
    """Write one line; characters the stream cannot encode are backslash-escaped."""
    encoding = getattr(stream, "encoding", None) or "utf-8"
    stream.write(text.encode(encoding, "backslashreplace").decode(encoding) + "\n")


def main(argv=None) -> int:
    """Run the CLI. Never raises and never prints a traceback: anything unexpected
    becomes a short "internal error" line naming only the exception class (exit 2)."""
    try:
        return _main(argv)
    except Exception as e:  # noqa: BLE001 - report, never traceback
        try:
            _emit(f"brain_validate: internal error ({type(e).__name__})", sys.stderr)
        except Exception:  # noqa: BLE001 - stderr itself is unusable
            pass
        return 2


def _main(argv) -> int:
    parser = argparse.ArgumentParser(
        prog="brain_validate.py",
        description="Validate a shared-brain vault, examples folder, intake note or proposal.",
    )
    parser.add_argument("path", help="vault root, examples root, or a single intake/proposal file")
    parser.add_argument("--strict", action="store_true", help="treat warnings as errors")
    parser.add_argument("--profile", choices=("default", "existing-vault"), default="default",
                        help="existing-vault checks note structure and Obsidian links only. "
                        + _PRIVACY_STEP)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)

    # Findings name files relative to the vault (projects/x.md), whatever path was
    # given: the folders above it (a home folder, say) are never part of the output,
    # and the privacy check of each shown path sees only the vault's own part.
    target = Path(args.path)
    try:
        if target.is_symlink():  # before is_dir()/is_file(), which would follow it
            findings = _symlink_argument(args.path)
        elif target.is_dir():
            link = vault_root_symlink(args.path)
            if link:
                findings = [symlink_finding(link, True)]
            elif args.profile == "default":
                findings = validate_vault(target)
            else:
                findings = validate_vault(target, profile=args.profile)
        elif args.profile == "existing-vault":
            raise UsageError("existing-vault requires a vault directory")
        elif target.is_file():
            findings = validate_single_file(target)
        elif os.path.lexists(target):
            findings = [Finding(shown_arg(args.path), 1, "file-error",
                                "not a regular file or folder (a pipe, socket or device);"
                                " not read")]
        else:
            raise UsageError(f"no such file or directory: {shown_arg(args.path)}")
    except UsageError as e:
        _emit(f"brain_validate: {e}", sys.stderr)
        return 2

    if args.strict:
        findings = [replace(f, severity="error") for f in findings]
    findings = sort_findings(findings)
    errors = sum(1 for f in findings if f.severity == "error")
    warnings = len(findings) - errors
    if args.format == "json":
        report = {"ok": errors == 0, "errors": errors, "warnings": warnings,
                  "findings": [f.to_dict() for f in findings]}
        if args.profile == "existing-vault":
            report.update(profile=args.profile, privacy=_PRIVACY_STEP)
        _emit(json.dumps(report, indent=2, sort_keys=True), sys.stdout)
    else:
        if args.profile == "existing-vault":
            _emit(_PRIVACY_STEP, sys.stderr)
        for f in findings:
            _emit(f.format(), sys.stdout)
        _emit(f"{errors} error(s), {warnings} warning(s)", sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):  # argparse messages can echo odd bytes too
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(errors="backslashreplace")
    sys.exit(main())
