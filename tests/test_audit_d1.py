"""Consolidated fix round D1: decoded frontmatter privacy, emphasis-wrapped secrets,
no echoed input values, crash-proof output, linear-time patterns, IPv4 version words."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import _util  # noqa: F401
import brain_validate as bv
from brain_validate import (
    Finding,
    load_schema,
    safe_text,
    scan_privacy,
    validate_intake_file,
    validate_proposal_file,
)
from test_audit_c1 import SAMPLES

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "brain_validate.py"
FIX = Path(__file__).parent / "fixtures"
UUID = "0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f"
INTAKE_NAME = f"2026-01-15-{UUID}-coder.md"
INTAKE = (FIX / "intake" / INTAKE_NAME).read_text(encoding="utf-8")
PROPOSAL_NAME = "2026-01-15-acme-website-status.md"
PROPOSAL = (FIX / "proposals" / PROPOSAL_NAME).read_text(encoding="utf-8")
CONFIG = (ROOT / "vault-template/_meta/publisher-config.json").read_text(encoding="utf-8")
SHA = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
# sha256 of the fixture intake note the fixture proposals cite
SOURCE_SHA = "a0e786eff19b2bff4324c64fb3b908b32cd688183183f777bbe2db8f93d3c634"
MARKER = "zqxmarker"


def names(text):
    return {name for _, name in scan_privacy(text)}


def run_main(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = bv.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def build(root, files):
    for rel, text in files.items():
        path = Path(root, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------- item 1

class DecodedFrontmatterPrivacyTests(unittest.TestCase):
    """Plain and escaped spellings of the same value are both flagged."""

    VALUES = {
        "email-address": ("alex" + "@" + "example.test",
                          '"alex' + "\\u0040" + 'example.test"'),
        "ipv4-address": (".".join(["10", "0", "0", "5"]),
                         '"10' + "\\u002e" + ".".join(["0", "0", "5"]) + '"'),
        "secret-assignment": ("pass" + "word=Xy7pQ2rT9",
                              '"pass' + "\\u0077" + 'ord=Xy7pQ2rT9"'),
    }

    def intake_rules(self, scope_value):
        text = INTAKE.replace("scope: projects/example-acme-website", "scope: " + scope_value)
        return {(f.rule, f.line) for f in validate_intake_file(
            INTAKE_NAME, text, load_schema("intake"))}

    def proposal_rules(self, created_by):
        text = PROPOSAL.replace("created_by: curator", "created_by: " + created_by)
        return {(f.rule, f.line) for f in validate_proposal_file(
            PROPOSAL_NAME, text, load_schema("proposal"))}

    def test_intake_plain_and_escaped(self):
        for name, (plain, escaped) in self.VALUES.items():
            for value in (plain, escaped):
                with self.subTest(name=name, value=value):
                    self.assertIn(("privacy-" + name, 5), self.intake_rules(value))

    def test_proposal_plain_and_escaped(self):
        for name, (plain, escaped) in self.VALUES.items():
            for value in (plain, escaped):
                with self.subTest(name=name, value=value):
                    self.assertIn(("privacy-" + name, 5), self.proposal_rules(value))

    def test_list_items_and_mapping_values(self):
        email = '"alex' + "\\u0040" + 'example.test"'
        inline = PROPOSAL.replace("status: pending", "status: pending\nnotes: [ok, " + email + "]")
        block = PROPOSAL.replace("status: pending",
                                 "status: pending\nnotes:\n  - who: " + email)
        for text in (inline, block):
            with self.subTest(text=text[:200]):
                found = validate_proposal_file(PROPOSAL_NAME, text, load_schema("proposal"))
                self.assertIn(("privacy-email-address", 8), {(f.rule, f.line) for f in found})

    def test_no_duplicate_of_raw_hit(self):
        plain = "alex" + "@" + "example.test"
        for text in (PROPOSAL.replace("created_by: curator", "created_by: " + plain),
                     PROPOSAL.replace("status: pending",
                                      "status: pending\nnotes:\n  - " + plain)):
            with self.subTest(text=text[:200]):
                found = validate_proposal_file(PROPOSAL_NAME, text, load_schema("proposal"))
                self.assertEqual(
                    len([f for f in found if f.rule == "privacy-email-address"]), 1)

    def test_clean_values_pass(self):
        for value in ('"Acme\\u0020website"', "projects/example-acme-website", '"v1\\u002e2"'):
            with self.subTest(value=value):
                self.assertFalse({r for r, _ in self.intake_rules(value)
                                  if r.startswith("privacy-")})
                self.assertFalse({r for r, _ in self.proposal_rules(value)
                                  if r.startswith("privacy-")})


# ---------------------------------------------------------------- item 2

class EmphasisTests(unittest.TestCase):
    def test_wrapped_samples_fire_the_same_rules(self):
        for name, sample in SAMPLES.items():
            for wrap in ("_", "__"):
                with self.subTest(name=name, wrap=wrap):
                    self.assertIn(name, names(sample))
                    self.assertEqual(names(wrap + sample + wrap), names(sample))
                    self.assertEqual(names("see " + wrap + sample + wrap + " now"),
                                     names(sample))

    def test_inner_underscores_stay(self):
        for text in ("DB_" + "PASS" + "WORD=Xy7pQ2rT9", SAMPLES["stripe-style-key"],
                     SAMPLES["github-token"]):
            with self.subTest(text=text):
                self.assertEqual(bv._EMPHASIS_EDGE_RE.sub(" ", text), text)
        self.assertEqual(names("DB_" + "PASS" + "WORD=Xy7pQ2rT9"), {"secret-assignment"})


# ---------------------------------------------------------------- item 3

def marker_vault(root):
    intake = {
        "agent": INTAKE.replace("agent: coder", "agent: " + MARKER),
        "date": INTAKE.replace("date: 2026-01-15", "date: " + MARKER),
        "source": INTAKE.replace(
            'source: "Launch checklist in the acme/website repository, reviewed 2026-01-15"',
            "source: " + MARKER + ": oops"),
        "tail": INTAKE.replace("agent: coder", 'agent: "coder" ' + MARKER),
        "key": INTAKE.replace("agent: coder", "agent: coder\n" + MARKER + ": x"),
        "dup": INTAKE.replace("agent: coder", "agent: coder\n" + MARKER + ": x\n"
                              + MARKER + ": y"),
    }
    files = {"_meta/publisher-config.json": CONFIG,
             "projects/example-acme-website.md": "---\ntitle: x\ndate: 2026-01-15\n"
             "type: project\ncategory: projects\n---\n\nSee [[" + MARKER + "]].\n",
             "projects/other.md": "---\ntitle: x\ndate: 2026-01-15\ntype: project\n"
             "category: " + MARKER + "\n---\n\nBody.\n"}
    for i, text in enumerate(intake.values()):
        uuid = UUID[:-1] + "abcdef"[i]
        files[f"intake/2026-01-15-{uuid}-coder.md"] = text.replace(UUID, uuid)
    ops = ('{"operations": [\n'
           '  {"op": "create_file", "path": "projects/' + MARKER + '?.md",'
           ' "expected_sha256": null, "content": "x"},\n'
           '  {"op": "create_file", "path": "_meta/' + MARKER + '.md",'
           ' "expected_sha256": null, "content": "x"},\n'
           '  {"op": "replace_once", "path": "projects/example-acme-website.md",'
           ' "expected_sha256": "' + MARKER + '", "old_text": "x", "new_text": "y"},\n'
           '  {"op": "replace_once", "path": "projects/example-acme-website.md",'
           ' "expected_sha256": "' + SHA + '", "old_text": "x", "new_text": "y",'
           ' "' + MARKER + '": 1}\n'
           ']}')
    proposal = (PROPOSAL.replace("mode: auto_apply", "mode: " + MARKER)
                .replace("created_at: \"2026-01-15T10:00:00+00:00\"",
                         "created_at: \"" + MARKER + "\"")
                .replace("proposal_id: acme-website-status", "proposal_id: " + MARKER)
                .replace("source_sha256: " + SOURCE_SHA, "source_sha256: " + MARKER)
                .replace("| verified_direct |", "| " + MARKER + " |")
                .replace("## Operations", "## " + MARKER + "\n\nx\n\n## " + MARKER
                         + "\n\n## Operations"))
    start = proposal.index("```json\n") + len("```json\n")
    end = proposal.index("\n```", start)
    files["intake/proposals/2026-01-15-acme-website-status.md"] = (
        proposal[:start] + ops + proposal[end:])
    files["intake/proposals/2026-01-16-bad-json.md"] = (
        proposal.replace("proposal_id: " + MARKER, "proposal_id: bad-json")[:start]
        + '{"' + MARKER + '" ' + MARKER + "}" + proposal[end:])
    files["intake/proposals/2026-01-17-bad-path.md"] = (
        proposal.replace("proposal_id: " + MARKER, "proposal_id: bad-path")
        .replace("intake_path: intake/", "intake_path: intake/" + MARKER))
    build(root, files)


class NoEchoTests(unittest.TestCase):
    def test_marker_never_echoed(self):
        with tempfile.TemporaryDirectory() as root:
            marker_vault(root)
            code, out, err = run_main(root)
            self.assertEqual(code, 1)
            self.assertNotIn(MARKER, out + err)
            jcode, jout, jerr = run_main(root, "--format", "json")
            self.assertEqual(jcode, 1)
            self.assertNotIn(MARKER, jout + jerr)
            rules = {f["rule"] for f in json.loads(jout)["findings"]}
        for rule in ("filename-mismatch", "intake-schema", "frontmatter", "proposal-schema",
                     "invalid-datetime", "claims-table", "op-path", "op-denied",
                     "operations-schema", "operations-json", "duplicate-section",
                     "broken-link", "note-category"):
            with self.subTest(rule=rule):
                self.assertIn(rule, rules)

    def test_unexpected_property_is_positional(self):
        errors = bv.validate_schema({"a": 1, MARKER: 2},
                                    {"type": "object", "additionalProperties": False})
        self.assertEqual(errors, ["$: unexpected property #1", "$: unexpected property #2"])
        text = INTAKE.replace("agent: coder", "agent: coder\n" + MARKER + ": x")
        found = [f for f in validate_intake_file(INTAKE_NAME, text, load_schema("intake"))
                 if f.rule == "intake-schema"]
        self.assertEqual([(f.line, f.message) for f in found],
                         [(4, "$: unexpected property #3")])

    def test_file_names_render_safely(self):
        name = "a\x1b[31mb" + "\udcff" + "\u2028" + "\u200b" + "\U000e0001"
        self.assertEqual(safe_text(name),
                         "a\\u001b[31mb\\udcff\\u2028\\u200b\\U000e0001")
        self.assertEqual(len(safe_text("x" * 500)), 200)
        finding = Finding(name + "/n.md", 1, "intake-filename", "m")
        for rendered in (finding.format(), json.dumps(finding.to_dict(), ensure_ascii=False)):
            with self.subTest(rendered=rendered):
                self.assertNotIn("\x1b", rendered)
                rendered.encode("utf-8")  # no lone surrogate left


# ---------------------------------------------------------------- item 4

def strict_run(*args):
    env = dict(os.environ, PYTHONIOENCODING="utf-8:strict")
    return subprocess.run([sys.executable, "-B", str(SCRIPT), *args], capture_output=True,
                          env=env, timeout=60)


class CrashProofTests(unittest.TestCase):
    def test_surrogate_property_name_and_path(self):
        ops = ('{"operations": [{"op": "create_file", "path": "projects/\\ud800.md",'
               ' "expected_sha256": null, "content": "x", "\\udcff": 1}]}')
        start = PROPOSAL.index("```json\n") + len("```json\n")
        end = PROPOSAL.index("\n```", start)
        with tempfile.TemporaryDirectory() as root:
            build(root, {"_meta/publisher-config.json": CONFIG,
                         "intake/proposals/" + PROPOSAL_NAME:
                         PROPOSAL[:start] + ops + PROPOSAL[end:]})
            for fmt in ("text", "json"):
                with self.subTest(fmt=fmt):
                    result = strict_run(root, "--format", fmt)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertNotIn(b"Traceback", result.stdout + result.stderr)

    def test_non_utf8_file_name(self):
        with tempfile.TemporaryDirectory() as root:
            build(root, {"intake/.gitkeep": ""})
            try:
                fd = os.open(os.path.join(os.fsencode(root), b"intake", b"\xff.md"),
                             os.O_CREAT | os.O_WRONLY, 0o600)
                os.close(fd)
            except (OSError, ValueError):
                self.skipTest("platform cannot create a non-UTF-8 file name")
            for fmt in ("text", "json"):
                with self.subTest(fmt=fmt):
                    result = strict_run(root, "--format", fmt)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertNotIn(b"Traceback", result.stdout + result.stderr)
                    self.assertIn(b"\\udcff", result.stdout)

    def test_unexpected_exception_is_one_line(self):
        original = bv.validate_vault

        def boom(root):
            raise RuntimeError(MARKER)

        bv.validate_vault = boom
        try:
            with tempfile.TemporaryDirectory() as root:
                code, out, err = run_main(root)
        finally:
            bv.validate_vault = original
        self.assertEqual(code, 2)
        self.assertEqual(err.strip(), "brain_validate: internal error (RuntimeError)")
        self.assertNotIn(MARKER, out + err)

    def test_broken_stdout_is_caught(self):
        class Broken(io.StringIO):
            def write(self, s):
                raise OSError("closed")

        with tempfile.TemporaryDirectory() as root:
            err = io.StringIO()
            with contextlib.redirect_stdout(Broken()), contextlib.redirect_stderr(err):
                build(root, {"intake/x.md": "x"})
                code = bv.main([root])
        self.assertEqual(code, 2)
        self.assertIn("internal error (OSError)", err.getvalue())


# ---------------------------------------------------------------- item 5

class LinearTimeTests(unittest.TestCase):
    N = 200000
    LINES = {
        "a-": "a-" * (N // 2),
        "a.": "a." * (N // 2),
        "_token:": "_token:" * (N // 7),
        "password:": "password:" * (N // 9),
        "x://": "x://" * (N // 4),
        "a@": "a" * N + "@",
        "backticks": "x" + "`" * 50000,
    }

    def assert_fast(self, label, func):
        start = time.monotonic()
        func()
        self.assertLess(time.monotonic() - start, 2.0, label)

    def test_scan_privacy(self):
        for label, line in self.LINES.items():
            with self.subTest(label=label):
                self.assert_fast(label, lambda line=line: scan_privacy(line))

    def test_each_pattern(self):
        for label, line in self.LINES.items():
            for pattern in bv.PRIVACY_PATTERNS:
                with self.subTest(label=label, pattern=pattern.name):
                    self.assert_fast(label, lambda p=pattern, s=line: p.regex.search(s))

    def test_whole_files(self):
        for label, line in self.LINES.items():
            with self.subTest(label=label):
                self.assert_fast(label, lambda line=line: validate_intake_file(
                    INTAKE_NAME, INTAKE + line + "\n", load_schema("intake")))
                self.assert_fast(label, lambda line=line: validate_proposal_file(
                    PROPOSAL_NAME, PROPOSAL + "\n" + line + "\n", load_schema("proposal")))
                self.assert_fast(label, lambda line=line: bv._link_findings(
                    "n.md", line + "\n", set()))


# ---------------------------------------------------------------- item 6

class Ipv4VersionWordTests(unittest.TestCase):
    def test_public_versions_are_exempt(self):
        for text in ("v" + ".".join(["1", "2", "3", "4"]),
                     "version " + ".".join(["2", "0", "0", "1"]),
                     "v " + ".".join(["1", "2", "3", "4"]),
                     "Release " + ".".join(["8", "8", "4", "4"]),
                     "v" + ".".join(["172", "15", "0", "1"]),
                     "v" + ".".join(["172", "32", "0", "1"]),
                     "v" + ".".join(["100", "63", "0", "1"]),
                     "v" + ".".join(["100", "128", "0", "1"])):
            with self.subTest(text=text):
                self.assertEqual(scan_privacy(text), [])

    def test_private_ranges_are_flagged(self):
        for text in ("v" + ".".join(["192", "168", "1", "20"]),
                     "Build " + ".".join(["172", "16", "0", "9"]),
                     "v " + ".".join(["10", "0", "0", "1"]),
                     "version " + ".".join(["127", "0", "0", "1"]),
                     "rev " + ".".join(["169", "254", "1", "1"]),
                     "ver " + ".".join(["100", "64", "0", "1"]),
                     "release " + ".".join(["100", "127", "0", "1"]),
                     "V" + ".".join(["172", "31", "255", "1"]),
                     "v" + ".".join(["0", "0", "0", "0"])):
            with self.subTest(text=text):
                self.assertIn("ipv4-address", names(text))

    def test_dead_code_removed(self):
        self.assertFalse(hasattr(bv, "_HEX4_RUN"))


if __name__ == "__main__":
    unittest.main()
