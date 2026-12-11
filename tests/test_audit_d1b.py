"""Fix round D1b: more privacy patterns, decoded-scan guards, file and line size limits."""

import base64
import contextlib
import io
import os
import tempfile
import time
import unittest
from pathlib import Path

import _util  # noqa: F401
import brain_validate as bv
from brain_validate import (
    MAX_FILE_BYTES,
    MAX_LINE_CHARS,
    scan_privacy,
    validate_intake_file,
    validate_proposal_file,
    validate_single_file,
    validate_vault,
)
from test_audit_c1 import (
    CONFIG,
    INTAKE,
    INTAKE_NAME,
    JSON_LINE,
    PROPOSAL,
    PROPOSAL_NAME,
    SAMPLES,
    SCHEMAS,
    build,
    escape_one,
    ops_json,
    with_ops,
)

CONFIG_REL = "_meta/publisher-config.json"
CONFIG_TEXT = (Path(__file__).resolve().parent.parent / "vault-template" / CONFIG_REL).read_text(
    encoding="utf-8")

MAC = ":".join(["02", "00", "5e", "10", "20", "30"])
IPV6 = "fe80" + "::" + "1"
LOOPBACK6 = "::" + "1"
SECRET = "Xy7p" + "Q2rT9"


def names(text):
    return {name for _, name in scan_privacy(text)}


def run_main(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = bv.main(list(argv))
    return code, out.getvalue(), err.getvalue()


# ---------------------------------------------------------------- item 1

class NewPatternTests(unittest.TestCase):
    def check(self, rule, flagged, clean):
        for text in flagged:
            with self.subTest(flagged=text):
                self.assertIn(rule, names(text))
                self.assertIn(rule, names("see _" + text + "_ and __" + text + "__"))
        for text in clean:
            with self.subTest(clean=text):
                self.assertNotIn(rule, names(text))

    def test_home_path(self):
        self.check(
            "home-path",
            ["/" + "home/coder/notes.md", "/" + "Users/chatbot/Desktop",
             "C:" + "\\Users\\" + "coder\\x", "c:" + "/users/" + "scheduler",
             "cd /" + "home/alexander/notes", "/" + "Users/Sam2/x"],
            ["/" + "home/user/x", "/" + "Users/you/x", "/" + "home/username",
             "C:" + "\\Users\\" + "me\\x", "/" + "Users/Alex/x", "/" + "home/sam",
             "/" + "home/name/x", "/" + "Users/example/x", "/" + "home/<name>/x",
             "/var" + "/home/coder", "~/notes", "/" + "home/", "/" + "Users/me_/x",
             # Reversed in slice 2: /home/<name> needs a further path segment.
             "cd /" + "home/alexander"],
        )

    def test_tailscale_key(self):
        key = "ts" + "key-"
        self.check("tailscale-key",
                   [key + "auth-k1a2b3c4d5", key + "0123456789"],
                   [key + "abc", "my" + key + "abcdefghijkl", "tskey is a prefix"])

    def test_labelled_mac_and_ipv6(self):
        for label in ("mac:", "MAC=", "hw_addr:", "bssid:", "mac: ", "ether "):
            with self.subTest(label=label):
                self.assertIn("mac-address", names(label + MAC))
        for label in ("addr:", "ip6=", "addr: ", "inet6 "):
            for address in (IPV6, LOOPBACK6):
                with self.subTest(label=label, address=address):
                    self.assertIn("ipv6-address", names(label + address))
        hex_run = ":".join(["ab", "cd", "ef", "01", "02", "03", "04"])
        for text in (hex_run, "std" + "::" + "vector", "id:" + "dead" + "::" + "beef"):
            with self.subTest(clean=text):
                self.assertEqual(names(text) & {"mac-address", "ipv6-address"}, set())

    def test_url_with_empty_user(self):
        self.check("url-credentials",
                   ["https://" + ":" + SECRET + "@" + "git.example" + ".test/x",
                    "redis://" + ":" + SECRET + "@" + "cache"],
                   ["https://" + "git.example" + ".test/x", "see https://:@x", "a://:"])

    def test_basic_auth(self):
        creds = base64.b64encode(b"sam:" + b"Pa55word").decode()
        self.check("basic-auth",
                   ["Authorization: Basic " + creds, "-H 'authorization: basic " + creds + "'",
                    "authorization=Basic " + creds, '"Authorization": "Basic ' + creds + '"'],
                   ["Authorization: Basic authentication is used",
                    "Authorization: Basic Authentication", "Basic " + creds,
                    "Authorization: Basic abc", "Authorization: Bearer abc"])

    def test_new_patterns_are_linear(self):
        n = 200000
        lines = ["/" + "home/" * (n // 5), "ts" + "key-" * (n // 6),
                 "Authorization: Basic " * (n // 21), "mac:" * (n // 4), "a:" * (n // 2),
                 "C:" + "\\Users\\" * (n // 7), "https://:" * (n // 9)]
        for line in lines:
            for pattern in bv.PRIVACY_PATTERNS:
                with self.subTest(line=line[:12], pattern=pattern.name):
                    start = time.monotonic()
                    pattern.regex.search(line)
                    self.assertLess(time.monotonic() - start, 2.0)


# ---------------------------------------------------------------- item 2

def escaped_cases():
    """(name, text, kind, line): every sample hidden behind a \\uXXXX escape in an
    operations string and in intake and proposal frontmatter."""
    cases = []
    for name, sample in SAMPLES.items():
        escaped = escape_one(sample)
        cases.append((name, with_ops(ops_json("text", "note " + escaped)), "proposal",
                      JSON_LINE))
        cases.append((name, PROPOSAL.replace("created_by: curator",
                                             'created_by: "' + escaped + '"'), "proposal", 5))
        cases.append((name, INTAKE.replace("scope: projects/example-acme-website",
                                           'scope: "' + escaped + '"'), "intake", 5))
    return cases


def privacy_findings(text, kind):
    if kind == "intake":
        found = validate_intake_file(INTAKE_NAME, text, SCHEMAS["intake"])
    else:
        found = validate_proposal_file(PROPOSAL_NAME, text, SCHEMAS["proposal"], CONFIG)
    return {(f.rule, f.line) for f in found if f.rule.startswith("privacy-")}


class DecodedScanGuardTests(unittest.TestCase):
    def test_only_the_decoded_pass_finds_escaped_samples(self):
        for name, text, kind, line in escaped_cases():
            with self.subTest(name=name, kind=kind, line=line):
                self.assertEqual(scan_privacy(text.split("\n")[line - 1]), [])
                if line == JSON_LINE:
                    self.assertEqual(scan_privacy(text.split("\n")[line]), [])
                self.assertIn(("privacy-" + name, line), privacy_findings(text, kind))

    def test_mutation_without_decoded_pass_finds_nothing(self):
        saved = bv._decoded_privacy_findings, bv._frontmatter_privacy_findings
        bv._decoded_privacy_findings = lambda *args, **kwargs: []
        bv._frontmatter_privacy_findings = lambda *args, **kwargs: []
        try:
            for name, text, kind, line in escaped_cases():
                with self.subTest(name=name, kind=kind, line=line):
                    self.assertEqual(privacy_findings(text, kind), set())
        finally:
            bv._decoded_privacy_findings, bv._frontmatter_privacy_findings = saved


# ---------------------------------------------------------------- item 3

def filler_line(size):
    return ("Acme launch notes. " * (size // 19 + 1))[:size]


def at_limit_intake():
    """An intake note of exactly MAX_FILE_BYTES with lines of exactly MAX_LINE_CHARS."""
    head = INTAKE.rstrip("\n") + "\n"
    lines, size = [], len(head.encode("utf-8"))
    while size + MAX_LINE_CHARS + 1 <= MAX_FILE_BYTES:
        lines.append(filler_line(MAX_LINE_CHARS))
        size += MAX_LINE_CHARS + 1
    lines.append(filler_line(MAX_FILE_BYTES - size - 1))
    text = head + "\n".join(lines) + "\n"
    assert len(text.encode("utf-8")) == MAX_FILE_BYTES
    return text


class SizeLimitTests(unittest.TestCase):
    def test_constants(self):
        self.assertEqual((MAX_FILE_BYTES, MAX_LINE_CHARS), (1048576, 20000))

    def test_file_at_limit_passes(self):
        text = at_limit_intake()
        with self.subTest(mode="function"):
            self.assertEqual(validate_intake_file(INTAKE_NAME, text, SCHEMAS["intake"]), [])
        with self.subTest(mode="vault"), \
                self.temp_vault({"intake/" + INTAKE_NAME: text, CONFIG_REL: CONFIG_TEXT}) as root:
            self.assertEqual(validate_vault(root), [])

    def test_oversize_files(self):
        big = at_limit_intake() + "x"
        files = {"intake/" + INTAKE_NAME: big,
                 "intake/proposals/" + PROPOSAL_NAME: PROPOSAL + "x" * MAX_FILE_BYTES,
                 "projects/big.md": "x\n" * (MAX_FILE_BYTES // 2 + 1),
                 "_meta/publisher-config.json": " " * (MAX_FILE_BYTES + 1)}
        with self.temp_vault(files) as root:
            found = {(f.path, f.rule) for f in validate_vault(root)}
            for rel in files:
                with self.subTest(rel=rel):
                    self.assertIn((rel, "file-too-large"), found)
            single = validate_single_file(Path(root, "intake", INTAKE_NAME))
            self.assertEqual([f.rule for f in single], ["file-too-large"])
            self.assertEqual(run_main(root)[0], 1)

    def test_oversize_file_is_not_read_in_full(self):
        reads = []
        real_read = os.read

        def counting_read(fd, n):
            data = real_read(fd, n)
            reads.append(len(data))
            return data

        with self.temp_vault({"intake/" + INTAKE_NAME: "x" * (3 * MAX_FILE_BYTES)}) as root:
            os.mkdir(os.path.join(root, "intake", "proposals"))  # an examples folder
            Path(root, ".brain-examples").write_text("", encoding="utf-8")
            bv.os.read = counting_read
            try:
                rules = [f.rule for f in validate_vault(root)]
            finally:
                bv.os.read = real_read
        self.assertEqual(rules, ["file-too-large"])
        self.assertEqual(sum(reads), MAX_FILE_BYTES + 1)

    def test_long_lines(self):
        secret_line = "pass" + "word=" + SECRET + " " + filler_line(MAX_LINE_CHARS)
        intake = INTAKE + secret_line + "\n"
        long_at = intake.count("\n")
        found = validate_intake_file(INTAKE_NAME, intake, SCHEMAS["intake"])
        self.assertEqual([(f.rule, f.line) for f in found], [("line-too-long", long_at)])
        exact = INTAKE + filler_line(MAX_LINE_CHARS) + "\n"
        self.assertEqual(validate_intake_file(INTAKE_NAME, exact, SCHEMAS["intake"]), [])
        proposal = PROPOSAL + "\n" + secret_line + "\n"
        found = validate_proposal_file(PROPOSAL_NAME, proposal, SCHEMAS["proposal"], CONFIG)
        self.assertEqual([f.rule for f in found], ["line-too-long"])
        note = ("---\ntitle: x\ndate: 2026-01-15\ntype: project\ncategory: projects\n---\n\n"
                + "[[gone]] " + filler_line(MAX_LINE_CHARS) + "\n")
        config = '{"writable_roots": ["projects/"],\n "deny": [], "pad": "' + "x" * (
            MAX_LINE_CHARS) + '"}\n'
        with self.temp_vault({"projects/a.md": note, "_meta/publisher-config.json": config,
                              "intake/" + INTAKE_NAME: intake}) as root:
            found = {(f.path, f.rule, f.line) for f in validate_vault(root)}
            self.assertEqual(found, {("projects/a.md", "line-too-long", 8),
                                     ("_meta/publisher-config.json", "line-too-long", 2),
                                     ("intake/" + INTAKE_NAME, "line-too-long", long_at)})
            self.assertEqual(bv.load_config(root)[0], {"writable_roots": [], "deny": []})
            self.assertEqual(run_main(root)[0], 1)

    def test_long_line_is_not_scanned(self):
        line = "x" * MAX_LINE_CHARS + " " + SAMPLES["email-address"]
        self.assertEqual(scan_privacy(line), [])
        self.assertEqual(bv._link_findings("n.md", "[[gone]]" + "x" * MAX_LINE_CHARS, set()),
                         [])

    @staticmethod
    @contextlib.contextmanager
    def temp_vault(files):
        with tempfile.TemporaryDirectory() as root:
            build(root, files)
            yield root


if __name__ == "__main__":
    unittest.main()
