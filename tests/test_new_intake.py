"""tools/brain_new_intake.py: create-only intake notes that always validate."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import date
from pathlib import Path

import _util  # noqa: F401
import brain_new_intake
import brain_validate as bv
from test_audit_c1 import SAMPLES

ROOT = Path(__file__).resolve().parent.parent
TOOL = str(ROOT / "tools" / "brain_new_intake.py")
VALIDATOR = str(ROOT / "tools" / "brain_validate.py")
EID = "5b6c7d8e-9f01-4a2b-8c3d-4e5f60718293"
NAME = f"2026-02-01-{EID}-coder.md"
PRIVATE = {name: SAMPLES[name] for name in ("email-address", "ipv4-address", "github-token")}


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = brain_new_intake.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def run_cli(*argv, stdin=b""):
    proc = subprocess.run([sys.executable, "-B", *argv], input=stdin, capture_output=True,
                          timeout=60)
    return proc.returncode, proc.stdout.decode("utf-8"), proc.stderr.decode("utf-8")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = os.path.realpath(tmp.name)
        self.vault = os.path.join(self.base, "vault")
        shutil.copytree(ROOT / "vault-template", self.vault)
        self.intake = os.path.join(self.vault, "intake")

    def args(self, **over):
        values = {"vault": self.vault, "agent": "coder", "scope": "projects/example-acme-website",
                  "source": "Launch checklist", "date": "2026-02-01",
                  "event-id": EID}
        values.update(over)
        out = []
        for key, value in values.items():
            if value is not None:
                out += ["--" + key, value]
        return out

    def listing(self):
        return sorted(os.listdir(self.intake))

    def assert_valid_vault(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(bv.main([self.vault, "--strict"]), 0, out.getvalue())


class WriteTests(Base):
    def test_happy_path(self):
        code, out, _ = run(*self.args(body="- The form works. (verified_direct, staging check)"))
        self.assertEqual((code, out), (0, "intake/" + NAME + "\n"))
        self.assertIn(NAME, self.listing())
        self.assert_valid_vault()

    def test_skeleton_body_is_valid(self):
        self.assertEqual(run(*self.args())[0], 0)
        text = Path(self.intake, NAME).read_text(encoding="utf-8")
        self.assertIn("## Claims", text)
        self.assertIn("TODO", text)
        self.assert_valid_vault()

    def test_title_and_tricky_values_round_trip(self):
        source = 'Chat: "launch" #3 \\ notes é'
        scope = "  Acme: website  "
        code, _, _ = run(*self.args(source=source, scope=scope, title="Status",
                                    body="- Done. (reported_claim, chat)"))
        self.assertEqual(code, 0)
        text = Path(self.intake, NAME).read_text(encoding="utf-8")
        data, body, _ = bv.parse_frontmatter(text)
        self.assertEqual((data["source"], data["scope"]), (source, scope))
        self.assertTrue(body.lstrip().startswith("# Status\n"))
        self.assert_valid_vault()

    def test_two_hosts_end_to_end(self):
        body_file = os.path.join(self.base, "body.md")
        Path(body_file).write_text("# Codex session\n\n- The contact form test passes on "
                                   "staging. (verified_direct, test run)\n", encoding="utf-8")
        first = run_cli(TOOL, *self.args(agent="claude-code", **{"event-id": None},
                                         body="- Alex asked for a launch date. (reported_claim,"
                                              " team chat)"))
        second = run_cli(TOOL, *self.args(agent="codex", scope="Acme website QA",
                                          source="Codex test session", date="2026-02-02",
                                          **{"event-id": None, "body-file": body_file}))
        self.assertEqual((first[0], second[0]), (0, 0), (first, second))
        matches = [bv.INTAKE_NAME_RE.match(name) for name in self.listing()]
        self.assertEqual(sorted(m.group(3) for m in matches if m), ["claude-code", "codex"])
        self.assertEqual(run_cli(VALIDATOR, self.vault, "--strict")[0], 0)

    def test_dry_run_writes_nothing(self):
        before = self.listing()
        code, out, _ = run(*self.args(), "--dry-run")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("intake/" + NAME + "\n---\n"))
        self.assertEqual(self.listing(), before)
        code, out, _ = run(*self.args(), "--dry-run", "--format", "json")
        data = json.loads(out)
        self.assertEqual((code, data["status"], data["path"]), (0, "dry-run", "intake/" + NAME))
        self.assertEqual(self.listing(), before)

    def test_stdin_body(self):
        body = "- Sam fixed the form. (reported_claim, chat)\n".encode()
        code, out, _ = run_cli(TOOL, *self.args(**{"body-file": "-"}), stdin=body)
        self.assertEqual(code, 0, out)
        self.assertTrue(Path(self.intake, NAME).read_bytes().endswith(b"\n\n" + body))

    def test_auto_event_id_and_date(self):
        code, out, _ = run(*self.args(**{"event-id": None, "date": None}), "--format", "json")
        self.assertEqual(code, 0)
        name = json.loads(out)["path"].split("/", 1)[1]
        m = bv.INTAKE_NAME_RE.match(name)
        self.assertEqual(m.group(1), date.today().isoformat())
        event_id = m.group(2)
        self.assertEqual(uuid.UUID(event_id).version, 4)
        self.assertEqual(str(uuid.UUID(event_id)), event_id)
        data, _, _ = bv.parse_frontmatter(Path(self.intake, name).read_text(encoding="utf-8"))
        self.assertEqual(data["event_id"], event_id)

    def test_exists_identical_is_ok(self):
        self.assertEqual(run(*self.args())[0], 0)
        code, out, _ = run(*self.args())
        self.assertEqual((code, out), (0, f"intake/{NAME}: already exists (identical)\n"))
        code, out, _ = run(*self.args(), "--format", "json")
        self.assertEqual((code, json.loads(out)["status"]), (0, "identical"))

    def test_exists_different_is_refused(self):
        self.assertEqual(run(*self.args())[0], 0)
        before = Path(self.intake, NAME).read_bytes()
        code, out, _ = run(*self.args(source="Another source"))
        self.assertEqual(code, 1)
        self.assertIn("exists; intake is create-only", out)
        self.assertEqual(Path(self.intake, NAME).read_bytes(), before)

    def test_duplicate_event_id_is_refused(self):
        self.assertEqual(run(*self.args())[0], 0)
        code, out, _ = run(*self.args(agent="codex"))
        self.assertEqual(code, 1)
        self.assertIn("[duplicate-event-id]", out)
        self.assertEqual(len([n for n in self.listing() if EID in n]), 1)


class RefusalTests(Base):
    def assert_refused(self, args, rule, secret=None):
        before = self.listing()
        for fmt in ("text", "json"):
            code, out, err = run(*args, "--format", fmt)
            with self.subTest(fmt=fmt):
                self.assertEqual(code, 1, out + err)
                if fmt == "text":
                    self.assertIn(rule, out)
                if secret is not None:
                    self.assertNotIn(secret, out + err)
                if fmt == "json":
                    data = json.loads(out)
                    self.assertEqual(data["status"], "refused")
                    self.assertTrue(any(f["rule"].startswith(rule.strip("[]"))
                                        for f in data["findings"]))
        self.assertEqual(self.listing(), before)

    def test_private_values(self):
        for name, value in PRIVATE.items():
            for where in ("source", "scope", "body"):
                with self.subTest(name=name, where=where):
                    text = f"seen at {value} today"
                    if where == "body":
                        text = f"- Reported {value} in chat. (reported_claim, chat)"
                    self.assert_refused(self.args(**{where: text}), "[privacy-" + name, value)

    def test_bad_flags(self):
        cases = [({"agent": "Coder"}, "[intake-schema]"), ({"agent": "../x"}, "[intake-schema]"),
                 ({"agent": "a/b"}, "[intake-schema]"), ({"date": "2026-02-30"}, "[invalid-date]"),
                 ({"date": "2026-2-1"}, "[intake-schema]"),
                 ({"event-id": "not-a-uuid"}, "[intake-schema]"),
                 ({"event-id": EID.upper()}, "[intake-schema]"),
                 ({"source": "   "}, "[intake-schema]"), ({"body": " \n"}, "[empty-body]"),
                 ({"body": "<details>\nhidden\n</details>"}, "[html-block]")]
        for over, rule in cases:
            with self.subTest(over=over):
                self.assert_refused(self.args(**over), rule)

    def test_title_cannot_mask_an_empty_body(self):
        body_file = Path(self.base, "empty.md")
        body_file.write_bytes(b"")
        for args in ({"body": ""}, {"body": " \n\u00a0"}, {"body": "\ufeff\n"},
                     {"body": " \ufeff\n"}, {"body": "\u200b\u2060"},
                     {"body-file": str(body_file)}):
            with self.subTest(args=args):
                self.assert_refused(self.args(title="Acme", **args), "[empty-body]")
        before = self.listing()
        args = self.args(title="Acme", **{"body-file": "-"})
        code, out, _ = run_cli(TOOL, *args, "--dry-run", stdin=b"\t\n")
        self.assertEqual(code, 1)
        self.assertIn("[empty-body]", out)
        self.assertEqual(self.listing(), before)

    def test_non_utf8_body_file(self):
        body_file = os.path.join(self.base, "body.md")
        Path(body_file).write_bytes(b"- caf\xe9 claim (reported_claim, chat)\n")
        self.assert_refused(self.args(**{"body-file": body_file}), "[encoding]", "caf")

    def test_missing_intake_is_refused(self):
        shutil.rmtree(self.intake)
        code, out, _ = run(*self.args())
        self.assertEqual(code, 1)
        self.assertIn("[intake-missing]", out)
        self.assertFalse(os.path.exists(self.intake))

    def test_missing_vault_is_a_usage_error(self):
        code, _, err = run(*self.args(vault=os.path.join(self.base, "nowhere")))
        self.assertEqual(code, 2)
        self.assertIn("--vault", err)

    @unittest.skipIf(os.name == "nt", "symlinks behave differently on Windows")
    def test_symlinked_intake_is_refused(self):
        elsewhere = os.path.join(self.base, "elsewhere")
        os.rename(self.intake, elsewhere)
        os.symlink(elsewhere, self.intake)
        before = sorted(os.listdir(elsewhere))
        for extra in ((), ("--dry-run",)):
            code, out, _ = run(*self.args(), *extra)
            self.assertEqual(code, 1)
            self.assertIn("[symlink]", out)
        self.assertEqual(sorted(os.listdir(elsewhere)), before)

    @unittest.skipIf(os.name == "nt", "symlinks behave differently on Windows")
    def test_symlinked_vault_root_is_refused(self):
        link = os.path.join(self.base, "vlink")
        os.symlink(self.vault, link)
        before = self.listing()
        for vault in (link, link + "/intake/.."):
            code, out, _ = run(*self.args(vault=vault))
            self.assertEqual(code, 1)
            self.assertIn("[symlink]", out)
            self.assertIn("Pass the real folder", out)
        self.assertEqual(self.listing(), before)


if __name__ == "__main__":
    unittest.main()
