"""Slice 2, chunk A2: home-path pattern, missing config fails closed in every vault,
symlinked vault roots in every CLI mode, special files on the command line."""

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import _util  # noqa: F401
from brain_validate import main, scan_privacy, validate_single_file, validate_vault
from test_audit_c1 import INTAKE, INTAKE_NAME, PROPOSAL_NAME, build
from test_audit_d3 import live, op, ops

ROOT = Path(__file__).resolve().parent.parent
TOOL = str(ROOT / "tools" / "brain_validate.py")
SAMPLE = ROOT / "examples" / "vault-sample"
H, U = "/" + "home/", "/" + "Users/"


def home_hit(text):
    return "home-path" in {name for _, name in scan_privacy(text)}


class HomePathTests(unittest.TestCase):
    def test_web_routes_and_placeholders_are_not_flagged(self):
        for text in ("GET /" + "users/42", "[x](/" + "users/settings)", H + "dashboard",
                     "POST " + H + "feed/7", "DELETE " + H + "feed/7/x", "/" + "users/me/profile",
                     "[x](" + H + "sam_smith/x)", "https://example.test" + H + "a/b",
                     H + "user/x", "'" + H + "you/x'", U + "me", U + "example/x",
                     "C:" + "\\Users\\username\\Desktop", "/var" + H + "coder/x"):
            with self.subTest(text=text):
                self.assertFalse(home_hit(text))

    def test_account_names_are_flagged(self):
        for text in (U + "alex.jones/x", H + "sam_smith/x", U + "user_john/x",
                     "~ is " + H + "alexr/notes", "C:" + "\\Users\\alex.jones\\Desktop",
                     "C:" + "/" + "Users/alex.jones/Desktop", "(" + H + "alexr/x)",
                     "path=" + H + "alexr/x", "`" + H + "alexr/x`", "dir:" + H + "alexr/x",
                     U + "Alexander"):
            with self.subTest(text=text):
                self.assertTrue(home_hit(text))
                self.assertTrue(home_hit("see _" + text + "_ and __" + text + "__"))

    def test_long_line_stays_fast(self):
        line = ("(" + H) * 600 + "x"
        start = time.perf_counter()
        scan_privacy(line)
        self.assertLess(time.perf_counter() - start, 1.0)


def findings(files, dirs=()):
    with tempfile.TemporaryDirectory() as root:
        build(root, files)
        for rel in dirs:
            os.makedirs(os.path.join(root, rel), exist_ok=True)
        return [(f.path, f.rule, f.severity) for f in validate_vault(root)]


class MissingConfigTests(unittest.TestCase):
    def test_intake_plus_other_folder_fails_closed(self):
        proposal = ops(op("create_file", "notes/x.md"))
        found = findings({"intake/" + INTAKE_NAME: INTAKE, "notes/a.md": "x\n",
                          "intake/proposals/" + PROPOSAL_NAME: proposal})
        rules = {rule for _, rule, severity in found if severity == "error"}
        self.assertIn("config-missing", rules)
        self.assertIn("op-not-writable", rules)

    def test_intake_only_without_proposals_needs_config(self):
        found = findings({"intake/" + INTAKE_NAME: INTAKE})
        self.assertEqual(found, [("_meta/publisher-config.json", "config-missing", "error")])

    def test_single_proposal_in_such_a_vault(self):
        with tempfile.TemporaryDirectory() as root:
            build(root, {"intake/" + INTAKE_NAME: INTAKE, "notes/a.md": "x\n",
                         "intake/proposals/" + PROPOSAL_NAME: live(ops(op("create_file",
                                                                         "notes/x.md")))})
            found = validate_single_file(Path(root, "intake", "proposals", PROPOSAL_NAME))
            self.assertIn("config-missing", {f.rule for f in found})

    def test_examples_folder_needs_no_config(self):
        self.assertEqual(findings({"intake/" + INTAKE_NAME: INTAKE, ".brain-examples": ""},
                                  dirs=["intake/proposals"]), [])
        self.assertEqual(validate_vault(SAMPLE), [])


@unittest.skipIf(os.name == "nt", "symlinks and $PWD behave differently on Windows")
class SymlinkedRootTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = os.path.realpath(self.tmp.name)
        self.real = os.path.join(self.base, "real")
        shutil.copytree(SAMPLE, self.real)
        os.symlink(self.real, os.path.join(self.base, "vlink"))
        self.proposal = "intake/proposals/" + sorted(os.listdir(SAMPLE / "intake/proposals"))[0]
        self.note = sorted(n for n in os.listdir(SAMPLE / "intake") if n.endswith(".md"))[0]

    def cli(self, cwd, arg):
        cwd = os.path.join(self.base, cwd)
        env = dict(os.environ, PWD=cwd)
        proc = subprocess.run([sys.executable, "-B", TOOL, arg], cwd=cwd, env=env,
                              capture_output=True, text=True, timeout=60)
        return proc.returncode, proc.stdout

    def test_symlinked_root_is_reported_in_every_mode(self):
        for cwd, arg in ((".", "vlink"), (".", "vlink/"), (".", "vlink/intake/.."),
                         (".", "vlink/./"), ("vlink", "."), ("vlink", self.proposal),
                         ("vlink/intake", self.note), ("vlink/intake", "..")):
            with self.subTest(cwd=cwd, arg=arg):
                code, out = self.cli(cwd, arg)
                self.assertEqual(code, 1)
                self.assertIn("[symlink]", out)
                self.assertIn("Pass the real folder", out)

    def test_real_folder_passes(self):
        for cwd, arg in ((".", "real"), ("real", "."), ("real", self.proposal),
                         ("real/intake", self.note), (".", self.real)):
            with self.subTest(cwd=cwd, arg=arg):
                self.assertEqual(self.cli(cwd, arg), (0, ""))

    def test_symlink_above_the_root_is_ignored(self):
        os.symlink(self.base, os.path.join(self.base, "up"))
        self.assertEqual(self.cli(".", "up/real"), (0, ""))
        self.assertEqual(self.cli("up/real", "."), (0, ""))


@unittest.skipUnless(hasattr(os, "mkfifo"), "needs named pipes")
class SpecialFileTests(unittest.TestCase):
    def test_fifo_is_a_file_error(self):
        with tempfile.TemporaryDirectory() as root:
            fifo = os.path.join(root, "pipe.md")
            os.mkfifo(fifo)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main([fifo])
        self.assertEqual(code, 1)
        self.assertIn("[file-error]", out.getvalue())
        self.assertNotIn("no such file", err.getvalue())


if __name__ == "__main__":
    unittest.main()
