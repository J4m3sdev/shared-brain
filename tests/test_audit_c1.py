"""Tests for audit round 3: decoded JSON privacy, long and unsafe paths, fences, IPs."""

import base64
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _util  # noqa: F401
import brain_validate as bv
from brain_validate import load_schema, scan_privacy, validate_intake_file, validate_proposal_file

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "brain_validate.py"
FIX = Path(__file__).parent / "fixtures"
PROPOSAL_NAME = "2026-01-15-acme-website-status.md"
PROPOSAL = (FIX / "proposals" / PROPOSAL_NAME).read_text(encoding="utf-8")
INTAKE_NAME = "2026-01-15-0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f-coder.md"
INTAKE = (FIX / "intake" / INTAKE_NAME).read_text(encoding="utf-8")
UUID = "0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f"
CONFIG = json.loads((ROOT / "vault-template/_meta/publisher-config.json").read_text("utf-8"))
SCHEMAS = {"intake": load_schema("intake"), "proposal": load_schema("proposal")}
SHA = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
JSON_START = PROPOSAL.index("```json\n") + len("```json\n")
JSON_END = PROPOSAL.index("\n```", JSON_START)
JSON_LINE = PROPOSAL[:JSON_START].count("\n")  # 1-based line of the ```json fence

# One runtime-built sample per privacy pattern.
SAMPLES = {
    "ipv4-address": ".".join(["10", "0", "0", "5"]),
    "ipv6-address": "fe80" + "::" + "1",
    "mac-address": ":".join(["02", "00", "5e", "10", "20", "30"]),
    "private-hostname": "nas." + "lan",
    "email-address": "alex" + "@" + "example" + ".test",
    "url-credentials": "https://" + "alex:" + "Pa55word" + "@" + "git.example" + ".test/x",
    "private-key": "-" * 5 + "BEGIN " + "RSA " + "PRIVATE" + " KEY" + "-" * 5,
    "pgp-private-key": "-" * 5 + "BEGIN PGP " + "PRIVATE" + " KEY BLOCK" + "-" * 5,
    "github-token": "gh" + "p_" + "A1b2" * 9,
    "api-key": "s" + "k-" + "a1B2" * 6,
    "stripe-style-key": "s" + "k_live_" + "a1B2c3D4e5F6g7",
    "google-api-key": "AI" + "za" + "Sy" + "A1b2C3d4" * 4 + "x",
    "jwt": "ey" + "JhbGciOiJIUzI1NiJ9" + "." + "eyJzdWIiOiIxMjM0In0" + "." + "abcDEF123_-xyz",
    "aws-access-key": "AK" + "IA" + "ABCDEFGHIJKLMNOP",
    "slack-token": "xo" + "xb-" + "1234567890-abc",
    "bearer-token": "Bearer " + "x" * 30,
    "secret-assignment": "pass" + "word=" + "Xy7pQ2rT9",
    "home-path": "/" + "home/" + "coder" + "/notes.md",
    "tailscale-key": "ts" + "key-" + "auth-" + "k1a2b3c4d5e6",
    "basic-auth": "Authorization: Basic " + base64.b64encode(b"alex:" + b"Pa55word").decode(),
}


def escape_one(sample):
    """sample as JSON string content with one character written as a \\uXXXX escape,
    chosen so that the raw text no longer matches any privacy pattern."""
    for i, c in enumerate(sample):
        escaped = (json.dumps(sample[:i])[1:-1] + "\\u%04x" % ord(c)
                   + json.dumps(sample[i + 1:])[1:-1])
        if not scan_privacy(escaped):
            return escaped
    raise AssertionError("no single escape hides the sample from the raw scan")


def ops_json(field, json_value):
    """An operations block whose `field` holds json_value (already JSON-escaped)."""
    op = {
        "content": '{"op": "create_file", "path": "projects/new-note.md", '
                   '"expected_sha256": null, "content": "%s"}',
        "new_text": '{"op": "replace_once", "path": "projects/example-acme-website.md", '
                    '"expected_sha256": "' + SHA + '", "old_text": "x", "new_text": "%s"}',
        "text": '{"op": "append_under_heading", "path": "projects/example-acme-website.md", '
                '"expected_sha256": "' + SHA + '", "heading": "## Sources and history", '
                '"text": "%s"}',
    }[field]
    return '{"operations": [\n  ' + (op % json_value) + "\n]}"


def as_review_hold(text):
    return text.replace("mode: auto_apply", "mode: review_hold").replace(
        "## Operations", "## Review Holds\n\nRewrites existing text.\n\n## Operations")


def with_ops(block):
    return PROPOSAL[:JSON_START] + block + PROPOSAL[JSON_END:]


def findings(text, vault_root=None):
    return validate_proposal_file(PROPOSAL_NAME, text, SCHEMAS["proposal"], CONFIG, vault_root)


def rules(text, vault_root=None):
    return {f.rule for f in findings(text, vault_root)}


def build(root, files):
    for rel, data in files.items():
        path = Path(root, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf-8")


def run_cli(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = bv.main(list(argv))
    return code, out.getvalue()


class DecodedJsonPrivacyTests(unittest.TestCase):
    def test_samples_cover_every_pattern(self):
        self.assertEqual(set(SAMPLES), {p.name for p in bv.PRIVACY_PATTERNS})
        for name, sample in SAMPLES.items():
            with self.subTest(name=name):
                self.assertIn((1, name), scan_privacy(sample))

    def test_every_pattern_after_escapes_in_every_field(self):
        """Each sample carries a \\uXXXX escape that the raw scan cannot see through, so
        only the decoded pass can report it, at the ```json fence line."""
        for name, sample in SAMPLES.items():
            escaped = escape_one(sample)
            for escape in ("\\n", "\\t"):
                for field in ("content", "new_text", "text"):
                    with self.subTest(name=name, escape=escape, field=field):
                        text = with_ops(ops_json(field, "note" + escape + escaped))
                        line = next(ln for ln in text.split("\n") if escaped in ln)
                        self.assertEqual(scan_privacy(line), [])
                        self.assertIn(("privacy-" + name, JSON_LINE),
                                      {(f.rule, f.line) for f in findings(text)})

    def test_unicode_escaped_email(self):
        email = "alex" + "\\u0040" + "example" + ".test"
        for field in ("content", "new_text", "text"):
            with self.subTest(field=field):
                found = findings(with_ops(ops_json(field, "mail " + email)))
                self.assertIn(("privacy-email-address", JSON_LINE),
                              {(f.rule, f.line) for f in found})

    def test_no_duplicate_when_raw_scan_already_found_it(self):
        address = SAMPLES["ipv4-address"]
        found = findings(with_ops(ops_json("text", "server " + address)))
        hits = [f for f in found if f.rule == "privacy-ipv4-address"]
        self.assertEqual(len(hits), 1)
        self.assertNotEqual(hits[0].line, JSON_LINE)  # reported where the raw text has it

    def test_clean_examples_pass(self):
        self.assertEqual(rules(PROPOSAL), set())
        for field in ("content", "new_text", "text"):
            with self.subTest(field=field):
                text = with_ops(ops_json(field, "Launch\\nwaits\\ton QA"))
                if field == "new_text":  # replace_once is never auto-applied
                    text = as_review_hold(text)
                self.assertEqual(rules(text), set())
        sample = ROOT / "examples" / "vault-sample"
        self.assertEqual(bv.validate_vault(sample), [])


class LongPathTests(unittest.TestCase):
    LONG = "a" * 300

    def long_proposal(self):
        long_intake = f"intake/2026-01-15-{UUID}-{self.LONG}.md"
        text = PROPOSAL.replace(f"intake/2026-01-15-{UUID}-coder.md", long_intake)
        return text.replace('"path": "projects/example-acme-website.md"',
                            f'"path": "projects/{self.LONG}.md"')

    def test_limits(self):
        def problems(path):
            return {r for r, _ in bv._op_path_problems(path, CONFIG)}

        self.assertIn("op-path", problems("projects/" + self.LONG + ".md"))
        self.assertIn("op-path", problems("projects/" + "/".join(["b" * 200] * 6) + "/x.md"))
        self.assertEqual(problems("projects/" + "c" * 250 + ".md"), set())
        self.assertEqual(bv._vault_path_state(".", "intake/" + self.LONG), "error")
        self.assertIsNotNone(bv._op_fs_problem(".", "projects/" + self.LONG))

    def test_vault_and_single_file(self):
        with tempfile.TemporaryDirectory() as root:
            build(root, {"intake/" + INTAKE_NAME: INTAKE,
                         "intake/proposals/" + PROPOSAL_NAME: self.long_proposal()})
            found = {f.rule for f in bv.validate_vault(root)}
            self.assertIn("op-path", found)
            self.assertIn("source-event-path", found)
            self.assertNotIn("file-error", found)
            code, out = run_cli(root)
            self.assertEqual(code, 1)
            self.assertNotIn("file-error", out)
            code, out = run_cli(str(Path(root, "intake/proposals", PROPOSAL_NAME)))
            self.assertEqual(code, 1)
            self.assertIn("[op-path]", out)
            self.assertIn("[source-event-path]", out)
            self.assertNotIn("file-error", out)


class UnsafePathCharacterTests(unittest.TestCase):
    def problems(self, path):
        return {r for r, _ in bv._op_path_problems(path, CONFIG)}

    def test_rejected(self):
        cases = [
            "projects/a" + chr(0xD800) + ".md",  # lone surrogate (Cs)
            "projects/a" + chr(0x2028) + ".md",  # line separator (Zl)
            "projects/a" + chr(0x2029) + ".md",  # paragraph separator (Zp)
            "projects/a" + chr(0xA0) + "b.md",  # no-break space (Zs)
            "projects/a" + chr(0x3000) + "b.md",  # ideographic space (Zs)
            "projects/a" + chr(0xA0) + "/b.md",  # segment ending in a non-ASCII space
            "projects/CON",
            "projects/con.md",
            "projects/Lpt9.txt.md",
            "projects/nul/x.md",
            "projects/aux",
            "projects/com1.md",
        ] + ["projects/a" + c + "b.md" for c in '?*"<>|']
        for path in cases:
            with self.subTest(path=repr(path)):
                self.assertIn("op-path", self.problems(path))

    def test_allowed(self):
        for path in ("projects/console.md", "projects/com10.md", "projects/a b.md",
                     "projects/auxiliary-notes.md"):
            with self.subTest(path=path):
                self.assertEqual(self.problems(path), set())

    def test_surrogate_never_raises_end_to_end(self):
        text = PROPOSAL.replace('"path": "projects/example-acme-website.md"',
                                '"path": "projects/a\\ud800.md"')
        text = text.replace('"text": "- 2026', '"text": "\\udfff - 2026')
        self.assertIn("op-path", rules(text, vault_root=Path(".")))
        with tempfile.TemporaryDirectory() as root:
            build(root, {"intake/" + INTAKE_NAME: INTAKE,
                         "intake/proposals/" + PROPOSAL_NAME: text})
            for target in (root, str(Path(root, "intake/proposals", PROPOSAL_NAME))):
                for fmt in ("text", "json"):
                    with self.subTest(target=target, fmt=fmt):
                        proc = subprocess.run(
                            [sys.executable, str(SCRIPT), target, "--format", fmt],
                            capture_output=True, text=True,
                        )
                        self.assertEqual(proc.returncode, 1, proc.stderr)
                        self.assertIn("op-path", proc.stdout)
                        self.assertNotIn("Traceback", proc.stderr)


class FenceTests(unittest.TestCase):
    def test_fence_regexes(self):
        for line, strict, loose in [
            ("```python", True, True),
            ("```", True, True),
            ("````", True, True),
            ("```inline``` text", False, False),
            ("~~~", True, True),
            ("~~~python", True, True),
            # Slice 3 (N11): a tilde fence's info string may hold spaces and tildes, so
            # this opens a fence under CommonMark and the intake ban refuses it too.
            ("~~~ section break ~~~", True, True),
        ]:
            with self.subTest(line=line):
                self.assertEqual(bool(bv._FENCE_RE.match(line)), strict)
                self.assertEqual(bool(bv._FENCE_LIKE_RE.match(line)), loose)

    def test_intake_body_not_swallowed(self):
        body = "\n```inline``` text\n\n- more claims\n"
        found = validate_intake_file(INTAKE_NAME, INTAKE + body, SCHEMAS["intake"])
        self.assertEqual(found, [])
        tilde = INTAKE + "\n~~~ section break ~~~\n\n- more claims\n"
        found = validate_intake_file(INTAKE_NAME, tilde, SCHEMAS["intake"])
        self.assertEqual([f.rule for f in found], ["no-code-blocks"])

    def test_links_after_such_lines_are_checked(self):
        # Reversed in slice 2: under CommonMark "~~~ section break ~~~" opens a tilde
        # fence (its info string may hold tildes), so [[gone2]] is code and skipped.
        text = "```inline``` text\n[[gone1]]\n~~~ section break ~~~\n[[gone2]]\n"
        found = bv._link_findings("note.md", text, set())
        self.assertEqual([f.line for f in found], [2])

    def test_proposal_headings_and_table_not_swallowed(self):
        heading = "## Claims & Provenance\n\n"
        text = PROPOSAL.replace(heading, heading + "```inline``` text\n\n")
        self.assertEqual(rules(text), set())


class AddressFalsePositiveTests(unittest.TestCase):
    def names(self, text):
        return {name for _, name in scan_privacy(text)}

    def test_ipv4_version_words(self):
        four = ".".join(["1", "2", "3", "4"])
        for word in ("release ", "Build ", "ver ", "REV ", "VERSION ", "v", "V"):
            with self.subTest(word=word):
                self.assertEqual(scan_privacy(word + four), [])
        for text in ("host " + four, "server " + four, "nav" + four):
            with self.subTest(text=text):
                self.assertIn("ipv4-address", self.names(text))

    def test_ipv6_group_counts(self):
        for text in ("dead" + "::" + "beef", "a" + "::" + "b", "1" + "::" + "2",
                     "slice a[" + "::" + "2]", "std" + "::" + "vector"):
            with self.subTest(text=text):
                self.assertEqual(scan_privacy(text), [])
        for text in ("fe80" + "::" + "1", "fd00" + "::" + "1", ":".join(["2001", "db8", "", "1"]),
                     "::" + "1", "::" + "ffff:a00:5", ":".join(["2001", "db8", "0", "0", "0",
                                                                "0", "0", "1"]),
                     "dead" + "::" + "beef:cafe"):
            with self.subTest(text=text):
                self.assertIn("ipv6-address", self.names(text))


if __name__ == "__main__":
    unittest.main()
