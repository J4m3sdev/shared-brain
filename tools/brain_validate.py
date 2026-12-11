#!/usr/bin/env python3
"""Validate a shared-brain vault (intake notes, proposals, notes, links).

Standard library only. Rules for intake and proposal frontmatter live in
schemas/*.schema.json; this file implements a small validator for the JSON
Schema keywords those files use, a parser for a small YAML subset, and the
privacy pattern table that other tools can import.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, NamedTuple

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
        return f"{self.path}:{self.line}: [{self.rule}] {self.message}"

    def to_dict(self) -> dict:
        return asdict(self)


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
        raise FrontmatterError(ln, f"expected 'key: value', got {body!r}")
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
            raise FrontmatterError(ln, f"duplicate key '{key}'")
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
        raise FrontmatterError(ln, f"duplicate key '{key}'")
    if not rest:
        raise FrontmatterError(ln, f"key '{key}' has no value (nested blocks are not supported)")
    mapping[key] = _parse_value(rest, ln)


def _check_tail(tail: str, ln: int) -> None:
    if tail.strip() and not re.match(r"\s+#", tail):
        raise FrontmatterError(ln, f"unexpected text after value: {tail.strip()!r}")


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
        raise FrontmatterError(ln, f"unsupported YAML syntax: {s!r}")
    return _parse_plain(s, ln)


def _parse_plain(s: str, ln: int) -> Any:
    m = re.search(r"\s#", s)
    if m:
        s = s[: m.start()]
    s = s.strip()
    if ": " in s or s.endswith(":"):
        raise FrontmatterError(ln, f"plain value contains ': '; quote it: {s!r}")
    if s in ("null", "Null", "NULL", "~"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if _INT_RE.match(s):
        return int(s)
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


def _same(a: Any, b: Any) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def validate_schema(instance: Any, schema: dict, defs: dict | None = None, path: str = "$") -> list[str]:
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
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            errors.append(f"{path}: {instance!r} does not match pattern {schema['pattern']}")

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
        for key in sorted(instance):
            if key in props:
                errors += validate_schema(instance[key], props[key], defs, f"{path}.{key}")
            elif extra is False:
                errors.append(f"{path}: unexpected property '{key}'")
            elif isinstance(extra, dict):
                errors += validate_schema(instance[key], extra, defs, f"{path}.{key}")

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
    regex: re.Pattern
    description: str


_DOT = r"\."
_OCTET = r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"
_HEX4 = r"[0-9a-f]{1,4}"
_HEX4_RUN = _HEX4 + r"(?::" + _HEX4 + r"){0,6}"
_TAILNET = "ts" + _DOT + "net"
_PRIVATE_SUFFIX = r"(?:" + _TAILNET + r"|local|lan|internal|home" + _DOT + r"arpa)"
_KEY_WORDS = r"(?:password|passwd|pwd|secret|client[_-]?secret|api[_-]?key|access[_-]?key|auth[_-]?token|access[_-]?token|token)"
_PLACEHOLDER = r"(?!<|\*{3}|redacted\b|none\b|null\b)"

PRIVACY_PATTERNS: tuple[PrivacyPattern, ...] = (
    PrivacyPattern(
        "ipv4-address",
        re.compile(r"(?<![0-9.])" + _OCTET + r"(?:" + _DOT + _OCTET + r"){3}(?![0-9]|" + _DOT + r"[0-9])"),
        "IPv4 address literal",
    ),
    PrivacyPattern(
        "ipv6-address",
        re.compile(
            r"(?<![0-9a-z:])(?:" + _HEX4 + r"(?::" + _HEX4 + r"){7}|" + _HEX4_RUN + r"::(?:" + _HEX4_RUN + r")?)(?![0-9a-z:])",
            re.IGNORECASE,
        ),
        "IPv6 address literal (full or compressed with a leading group)",
    ),
    PrivacyPattern(
        "mac-address",
        re.compile(r"(?<![0-9a-z:-])[0-9a-f]{2}([:-])[0-9a-f]{2}(?:\1[0-9a-f]{2}){4}(?![0-9a-z:-])", re.IGNORECASE),
        "MAC address",
    ),
    PrivacyPattern(
        "private-hostname",
        re.compile(
            r"(?<![0-9a-z.-])[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:" + _DOT + r"[a-z0-9-]+)*" + _DOT + _PRIVATE_SUFFIX + r"(?![0-9a-z-])",
            re.IGNORECASE,
        ),
        "tailnet or internal hostname",
    ),
    PrivacyPattern(
        "private-key",
        re.compile("-----" + "BEGIN" + r" (?:[A-Z0-9]+ )*" + "PRIVATE" + " KEY" + "-----"),
        "PEM private key block",
    ),
    PrivacyPattern(
        "github-token",
        re.compile(r"\b(?:" + "gh" + r"[pousr]" + "_" + r"[A-Za-z0-9]{20,}|" + "github" + "_pat_" + r"[A-Za-z0-9_]{20,})"),
        "GitHub token",
    ),
    PrivacyPattern(
        "api-key",
        re.compile(r"(?<![A-Za-z0-9_-])" + "s" + "k-" + r"[A-Za-z0-9_-]{20,}"),
        "secret API key with an sk- style prefix",
    ),
    PrivacyPattern(
        "aws-access-key",
        re.compile(r"\b(?:" + "AK" + "IA|" + "AS" + r"IA)[0-9A-Z]{16}\b"),
        "AWS access key id",
    ),
    PrivacyPattern(
        "slack-token",
        re.compile(r"\b" + "xo" + r"x[abposr]-[A-Za-z0-9-]{10,}"),
        "Slack token",
    ),
    PrivacyPattern(
        "bearer-token",
        re.compile(r"\bbearer\s+[A-Za-z0-9._~+/=-]{20,}", re.IGNORECASE),
        "bearer token",
    ),
    PrivacyPattern(
        "secret-assignment",
        re.compile(r"\b" + _KEY_WORDS + r"\s*[:=]\s*" + _PLACEHOLDER + r"[\"']?[^\s\"'<]{6,}", re.IGNORECASE),
        "password, secret or token assigned a value",
    ),
)


def scan_privacy(text: str) -> list[tuple[int, str]]:
    """Return sorted, unique (line, pattern_name) hits; lines are 1-based."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    hits = set()
    for ln, line in enumerate(text.split("\n"), 1):
        for pattern in PRIVACY_PATTERNS:
            if pattern.regex.search(line):
                hits.add((ln, pattern.name))
    return sorted(hits)
