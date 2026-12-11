"""Tests for the audit fixes: schema anchoring, op paths, robustness, privacy, speed."""

import contextlib
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import _util  # noqa: F401
import brain_validate as bv
from brain_validate import (
    FrontmatterError,
    load_schema,
    parse_frontmatter,
    scan_privacy,
    validate_proposal_file,
    validate_schema,
    validate_vault,
)

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).parent / "fixtures"
PROPOSAL_NAME = "2026-01-15-acme-website-status.md"
PROPOSAL = (FIX / "proposals" / PROPOSAL_NAME).read_text(encoding="utf-8")
INTAKE_NAME = "2026-01-15-0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f-coder.md"
INTAKE = (FIX / "intake" / INTAKE_NAME).read_text(encoding="utf-8")
CONFIG = json.loads((ROOT / "vault-template/_meta/publisher-config.json").read_text("utf-8"))
SCHEMA = load_schema("proposal")
SHA = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
OP_PATH = '"path": "projects/example-acme-website.md"'


def proposal_rules(text):
    return {f.rule for f in validate_proposal_file(PROPOSAL_NAME, text, SCHEMA, CONFIG)}


def names(text):
    return {name for _, name in scan_privacy(text)}


def build(root, files):
    for rel, data in files.items():
        path = Path(root, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))


def run_cli(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = bv.main(list(argv))
    return code, out.getvalue()


class SchemaPatternTests(unittest.TestCase):
    good = {
        "schema_version": 1, "proposal_id": "acme-website-status",
        "created_at": "2026-01-15T09:30:00+00:00", "created_by": "curator",
        "mode": "auto_apply", "status": "pending",
        "source_events": [{
            "event_id": "0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f",
            "intake_path": "intake/" + INTAKE_NAME, "source_sha256": SHA,
        }],
    }

    def test_trailing_newline_rejected(self):
        self.assertEqual(validate_schema(self.good, SCHEMA), [])
        bad_agent = {**self.good, "created_by": "curator\n"}
        self.assertTrue(validate_schema(bad_agent, SCHEMA))
        event = {**self.good["source_events"][0], "source_sha256": SHA + "\n"}
        self.assertTrue(validate_schema({**self.good, "source_events": [event]}, SCHEMA))
        # The schema's path pattern allows any non-backslash character, so the
        # validator's control-character check is what rejects this one.
        text = PROPOSAL.replace(OP_PATH, '"path": "projects/x.md\\n"')
        self.assertIn("op-path", proposal_rules(text))

    def test_ascii_digits_and_escaped_dollar(self):
        arabic_year = "".join(chr(0x0660 + int(d)) for d in "2026")
        date_pattern = {"pattern": r"^\d{4}-\d{2}-\d{2}$"}
        self.assertTrue(validate_schema(arabic_year + "-01-15", date_pattern))
        self.assertEqual(validate_schema("a$", {"pattern": r"^a\$"}), [])
        self.assertTrue(validate_schema("a\n", {"pattern": "^a$"}))


class OpPathTests(unittest.TestCase):
    def problems(self, path):
        return {rule for rule, _ in bv._op_path_problems(path, CONFIG)}

    def test_rejected(self):
        cases = [
            "projects/a" + chr(1) + ".md",
            "projects/a" + chr(127) + ".md",
            "projects/" + chr(0x202E) + "dm.md",  # right-to-left override
            "projects/a" + chr(0x200B) + ".md",  # zero-width space (Cf)
            "projects/a.md ",
            "projects/a.",
            "projects/sub./a.md",
            "projects/sub /a.md",
            "projects/a:b.md",
            "projects/.hidden.md",
            "projects/.obsidian/x.md",
        ]
        for path in cases:
            with self.subTest(path=path):
                self.assertIn("op-path", self.problems(path))

    def test_root_folder_itself(self):
        self.assertEqual(self.problems("projects"), {"op-not-writable"})
        self.assertTrue(self.problems("projects/"))
        self.assertEqual(self.problems("projects/a.md"), set())
        self.assertEqual(self.problems("Current State.md"), set())

    def test_in_a_proposal(self):
        text = PROPOSAL.replace(OP_PATH, '"path": "projects/a\\u202e.md"')
        self.assertIn("op-path", proposal_rules(text))


class RobustnessTests(unittest.TestCase):
    def test_huge_integer(self):
        with self.assertRaises(FrontmatterError) as ctx:
            parse_frontmatter("---\nn: " + "1" * 5000 + "\n---\n")
        self.assertIn("digits", ctx.exception.msg)

    def test_list_inside_mapping_item_rejected(self):
        with self.assertRaises(FrontmatterError) as ctx:
            parse_frontmatter("---\nitems:\n  - key: [1, 2]\n---\n")
        self.assertEqual(ctx.exception.line, 3)
        self.assertIn("flat values only", ctx.exception.msg)

    def test_deeply_nested_operations_json(self):
        start = PROPOSAL.index('{"operations"')
        end = PROPOSAL.index("```", start)
        deep = '{"operations": ' + "[" * 100000 + "]" * 100000 + "}\n"
        self.assertIn("operations-json", proposal_rules(PROPOSAL[:start] + deep + PROPOSAL[end:]))

    def test_deeply_nested_config(self):
        with tempfile.TemporaryDirectory() as root:
            build(root, {"_meta/publisher-config.json": "[\n" * 100000 + "]\n" * 100000})
            self.assertEqual([f.rule for f in validate_vault(root)], ["config-json"])

    def test_bad_file_does_not_abort_vault(self):
        bad = INTAKE.replace("agent: coder", "agent: coder\nn: " + "9" * 5000)
        other = INTAKE_NAME.replace("0f8c1e2a", "1f8c1e2a")
        with tempfile.TemporaryDirectory() as root:
            build(root, {"intake/" + INTAKE_NAME: INTAKE, "intake/" + other: bad,
                         "intake/proposals/.gitkeep": "", ".brain-examples": ""})
            found = validate_vault(root)
            self.assertEqual({(f.path, f.rule) for f in found},
                             {("intake/" + other, "frontmatter")})
            self.assertEqual(run_cli(root)[0], 1)

    def test_unexpected_exception_becomes_finding(self):
        other = INTAKE_NAME.replace("0f8c1e2a", "1f8c1e2a")
        real = bv.validate_intake_file

        def flaky(path, text, schema):
            if path.endswith(other):
                raise RuntimeError("boom")
            return real(path, text, schema)

        with tempfile.TemporaryDirectory() as root:
            build(root, {"intake/" + INTAKE_NAME: INTAKE,
                         "intake/" + other: INTAKE.replace("0f8c1e2a", "1f8c1e2a"),
                         "intake/proposals/.gitkeep": "", ".brain-examples": ""})
            with mock.patch.object(bv, "validate_intake_file", side_effect=flaky):
                found = validate_vault(root)
                code, out = run_cli(root)
        self.assertEqual([(f.path, f.rule, f.message) for f in found],
                         [("intake/" + other, "file-error",
                           "unexpected RuntimeError while checking this file")])
        self.assertEqual(code, 1)
        self.assertNotIn("boom", out)

    def test_non_utf8_single_file(self):
        with tempfile.TemporaryDirectory() as root:
            build(root, {"intake/" + INTAKE_NAME: b"---\nsource: \xff\xfe\n---\n"})
            code, out = run_cli(str(Path(root, "intake", INTAKE_NAME)))
        self.assertEqual(code, 1)
        self.assertIn("[encoding]", out)


class PrivacyPatternTests(unittest.TestCase):
    def test_new_patterns(self):
        email = "alex" + "@" + "example" + ".test"
        cases = [
            ("DB_" + "PASS" + "WORD=" + "Xy7pQ2rT9", "secret-assignment"),
            ('{"pass' + 'word": "' + "s3cretValue9" + '"}', "secret-assignment"),
            ("contact " + email, "email-address"),
            ("https://" + "alex:" + "Pa55word" + "@" + "git.example" + ".test/repo",
             "url-credentials"),
            ("s" + "k_live_" + "a1B2c3D4e5F6g7", "stripe-style-key"),
            ("s" + "k_test_" + "a1B2c3D4e5F6g7", "stripe-style-key"),
            ("AI" + "za" + "Sy" + "A1b2C3d4" * 4 + "x", "google-api-key"),
            ("ey" + "JhbGciOiJIUzI1NiJ9" + "." + "eyJzdWIiOiIxMjM0In0" + "." + "abcDEF123_-xyz",
             "jwt"),
            ("-" * 5 + "BEGIN PGP " + "PRIVATE" + " KEY BLOCK" + "-" * 5, "pgp-private-key"),
            ("loopback " + "::" + "1", "ipv6-address"),
            ("listen on [" + "::" + "1" + "]", "ipv6-address"),
            ("open wiki." + "corp", "private-hostname"),
            ("see portal." + "intranet" + " today", "private-hostname"),
            ("box." + "localdomain", "private-hostname"),
            ("ssh nas." + "lan" + ".", "private-hostname"),
        ]
        for text, expected in cases:
            with self.subTest(expected=expected, text=text):
                self.assertIn(expected, names(text))

    def test_false_positives_fixed(self):
        clean = [
            "edit settings" + ".local" + ".json first",
            "config" + ".local" + ".yml and notes" + ".lan" + ".md",
            "version " + ".".join(["1", "2", "3", "4"]),
            "Version " + ".".join(["2", "0", "1", "7"]),
            "v" + ".".join(["1", "0", "0", "5"]),
            ".".join(["1", "2", "3", "400"]),
            "pass" + "word: changed",
            "pass" + "word: changed.",
            "pass" + 'word: "redacted"',
            "pass" + "word: 'REDACTED'",
            "tok" + "en: <redacted>",
            "the password_policy: strict",
        ]
        for text in clean:
            with self.subTest(text=text):
                self.assertEqual(scan_privacy(text), [])

    def test_proposals_are_scanned(self):
        email = "sam" + "@" + "example" + ".test"
        text = PROPOSAL.replace("| launch checklist |", "| " + email + " |")
        self.assertIn("privacy-email-address", proposal_rules(text))
        self.assertEqual(proposal_rules(PROPOSAL), set())


class InlineCodeTests(unittest.TestCase):
    def test_masking(self):
        mask = bv._mask_inline_code
        self.assertEqual(mask("a `[[x]]` b"), "a " + " " * 7 + " b")
        self.assertEqual(mask("``a`b``"), " " * 7)
        self.assertEqual(mask("`[[x]]"), "`[[x]]")
        self.assertEqual(mask("``x` [[y]]"), "``x` [[y]]")

    def test_long_backtick_runs_are_fast(self):
        # Lines start with "x" so they are not read as code fences.
        lines = ["x" + "`" * 8000 + " [[gone]]", "x" + "`a" * 8000,
                 "x" + "`" * 8000 + "y" + "``" * 4000]
        started = time.monotonic()
        found = bv._link_findings("note.md", "\n".join(lines), set())
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual([(f.line, f.rule) for f in found], [(1, "broken-link")])


class DateTimeTests(unittest.TestCase):
    def test_fractional_seconds(self):
        self.assertTrue(bv._is_aware_datetime("2026-01-15T10:00:00.5+00:00"))
        self.assertTrue(bv._is_aware_datetime("2026-01-15T10:00:00.1234567Z"))
        text = PROPOSAL.replace("2026-01-15T10:00:00+00:00", "2026-01-15T10:00:00.5+00:00")
        self.assertEqual(proposal_rules(text), set())


class ClaimsTableTests(unittest.TestCase):
    def test_stops_at_blank_line_and_skips_fences(self):
        heading = "## Claims & Provenance\n\n"
        fenced = heading + "```\n| not | a | table |\n```\n\n"
        text = PROPOSAL.replace(heading, fenced)
        self.assertEqual(proposal_rules(text), set())
        table_end = PROPOSAL.index("\n\n## Operations")
        # Reversed in the PR #2 fix round: a second table could spoof the claims, so a
        # '|' line after the table is a claims-table error.
        stray = PROPOSAL[:table_end] + "\n\n| stray | pipe | line |" + PROPOSAL[table_end:]
        self.assertEqual(proposal_rules(stray), {"claims-table"})

    def test_empty_cell_warning(self):
        text = PROPOSAL.replace('| "blocked on contact form" |', "|  |")
        found = validate_proposal_file(PROPOSAL_NAME, text, SCHEMA, CONFIG)
        self.assertEqual([(f.rule, f.severity, f.message) for f in found],
                         [("claims-empty-cell", "warning", "empty cell(s): quote")])


if __name__ == "__main__":
    unittest.main()
