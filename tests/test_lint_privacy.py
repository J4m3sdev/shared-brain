"""Slice 3 part B: tools/brain_lint_privacy.py, the repo-wide privacy lint."""

import ast
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _util  # noqa: F401
import brain_lint_privacy as blp
import brain_validate as bv

ROOT = Path(__file__).resolve().parent.parent
LINTER = ROOT / "tools" / "brain_lint_privacy.py"
HOOK = ROOT / "tools" / "pre-commit-hook.sh"
GIT = shutil.which("git")

# Every sensitive-looking value is assembled at runtime so the repo has no literals.
EMAIL = "sam.ops" + "@" + "acme-mail" + ".example"
IPV4 = ".".join(["10", "20", "30", "40"])
GH = "gh" + "p_" + "Q7w" * 10
DENY_TERM = "Zqx" + "corpwidget"
JSON_KEYS = {"ok", "exit_code", "mode", "scanned", "skipped", "findings", "errors"}


def git(cwd, *args, check=True):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, check=check)


def checkout_index_mode(rel):
    """The git index mode of rel in this checkout ("100755"), or None when git or a
    work tree is not available (a source tarball, a container without git)."""
    if GIT is None:
        return None
    done = git(ROOT, "ls-files", "-s", "--", rel, check=False)
    if done.returncode != 0 or not done.stdout:
        return None
    return done.stdout.split()[0].decode("ascii")


class LintCase(unittest.TestCase):
    def setUp(self):
        # Never let a surrounding git (a hook's GIT_DIR, the user's config) leak in.
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for key in [k for k in os.environ if k.startswith("GIT_")]:
            del os.environ[key]
        os.environ.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name)) / "repo"
        self.root.mkdir()
        self.write("README.md", "# Acme\n\nNotes for www.example.test, by Alex and Sam.\n")
        self.write("tools/x.py", "VALUE = 1\n")

    def write(self, rel, text, data=None):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if data is None:
            path.write_text(text, encoding="utf-8")
        else:
            path.write_bytes(data)
        return path

    def init_git(self, ignore=True):
        if GIT is None:
            self.skipTest("git is not installed")
        git(self.root, "init", "-q")
        if ignore:
            self.write(".gitignore", blp.DENY_FILE + "\n")

    def lint(self, *args, root=True):
        argv = (["--root", str(self.root)] if root else []) + list(args)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = blp.main(argv)
        text = out.getvalue() + err.getvalue()
        self.assertNotIn("Traceback", text)
        for secret in (EMAIL, IPV4, GH, DENY_TERM, DENY_TERM.casefold()):
            self.assertNotIn(secret, text)
        return code, out.getvalue(), err.getvalue()

    def lint_json(self, *args):
        code, out, _ = self.lint("--json", *args)
        data = json.loads(out)
        self.assertEqual(set(data), JSON_KEYS)
        self.assertEqual(data["exit_code"], code)
        return data

    def rules(self, data):
        return {(f["path"], f["line"], f["rule"]) for f in data["findings"]}


class ScanTests(LintCase):
    def test_clean_tree_passes(self):
        code, out, err = self.lint()
        self.assertEqual((code, out), (0, ""))
        self.assertIn("0 finding(s); scanned 2 file(s) (walk)", err)

    def test_findings_name_file_line_rule_only(self):
        self.write("docs/a.md", "ok\nmail " + EMAIL + "\nhost " + IPV4 + "\n")
        self.write("tools/y.py", "X = 1\nT = '" + GH + "'\n")
        code, out, _ = self.lint()
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines(), [
            "docs/a.md:2: [privacy-email-address]",
            "docs/a.md:3: [privacy-ipv4-address]",
            "tools/y.py:2: [privacy-github-token]",
        ])

    def test_long_line_is_scanned_in_windows(self):
        self.write("a.md", "x" * (bv.MAX_LINE_CHARS + 5000) + " " + IPV4 + "\n")
        data = self.lint_json()
        self.assertEqual(self.rules(data), {("a.md", 1, "privacy-ipv4-address")})

    def test_binary_symlink_and_large_files_are_skipped(self):
        self.write("blob.bin", None, b"\0\1" + EMAIL.encode())
        self.write("big.md", "a\n" * (bv.MAX_FILE_BYTES // 2) + EMAIL + "\n")
        outside = self.root.parent / "outside.md"
        outside.write_text(EMAIL + "\n", encoding="utf-8")
        try:
            os.symlink(outside, self.root / "link.md")
            os.symlink(self.root.parent, self.root / "linkdir")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        data = self.lint_json()
        self.assertEqual((data["exit_code"], data["findings"]), (0, []))
        self.assertEqual(data["skipped"], {"binary": 1, "too-large": 1, "symlink": 2,
                                           "not-regular": 0, "missing": 0})
        data = self.lint_json(str(self.root / "link.md"))
        self.assertEqual((data["exit_code"], data["skipped"]["symlink"]), (0, 1))

    def test_walk_skips_git_caches_and_pr1_folders(self):
        for rel in (".git/notes.md", "__pycache__/m.md", ".ruff_cache/x.md", "pr1-abc/n.md",
                    "sub/__pycache__/m.md"):
            self.write(rel, EMAIL + "\n")
        self.assertEqual(self.lint()[0], 0)

    def test_explicit_paths(self):
        self.write("docs/a.md", EMAIL + "\n")
        self.write("docs/b.md", "fine\n")
        data = self.lint_json(str(self.root / "docs" / "b.md"))
        self.assertEqual((data["exit_code"], data["mode"], data["scanned"]), (0, "paths", 1))
        data = self.lint_json(str(self.root / "docs"))
        self.assertEqual(self.rules(data), {("docs/a.md", 1, "privacy-email-address")})

    def test_json_shape(self):
        self.write("a.md", EMAIL + "\n")
        data = self.lint_json()
        self.assertEqual(data["ok"], False)
        self.assertEqual(data["findings"], [{"path": "a.md", "line": 1,
                                             "rule": "privacy-email-address"}])
        self.assertEqual(data["errors"], [])
        self.assertEqual(set(data["skipped"]), set(blp.SKIP_KINDS))


class ExitCodeTests(LintCase):
    def test_exit_codes(self):
        self.assertEqual(self.lint()[0], 0)
        self.write("a.md", IPV4 + "\n")
        self.assertEqual(self.lint()[0], 1)
        self.assertEqual(self.lint("--bogus")[0], 2)
        self.assertEqual(self.lint(str(self.root / "missing.md"))[0], 2)
        self.assertEqual(self.lint("--root", str(self.root / "nope"), root=False)[0], 2)

    def test_staged_needs_git_and_no_paths(self):
        code, _, err = self.lint("--staged")  # not a git work tree
        self.assertEqual(code, 2)
        self.assertIn("git", err)
        self.assertEqual(self.lint("--staged", "README.md")[0], 2)

    def test_internal_error_is_one_line(self):
        err = io.StringIO()
        with mock.patch.object(blp, "lint", side_effect=RuntimeError("x")), \
                contextlib.redirect_stderr(err):
            self.assertEqual(blp.main(["--root", str(self.root)]), 2)
        self.assertEqual(err.getvalue(), "brain_lint_privacy: internal error (RuntimeError)\n")

    def test_cli_runs_without_traceback(self):
        done = subprocess.run(["python3", str(LINTER), "--root", str(self.root), "--json"],
                              capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(json.loads(done.stdout)["ok"])


class DenyListTests(LintCase):
    def test_deny_term_case_insensitive_and_not_echoed(self):
        self.write(blp.DENY_FILE, "# local terms\n\n" + DENY_TERM + "\n")
        self.write("notes.md", "ok\nmet " + DENY_TERM.upper() + " today\n")
        code, out, _ = self.lint()
        self.assertEqual(code, 1)
        self.assertEqual(out, "notes.md:2: [deny-term]\n")  # the deny-list itself is skipped

    def test_custom_deny_file_outside_repo(self):
        deny = self.root.parent / "terms.txt"
        deny.write_text(DENY_TERM + "\n", encoding="utf-8")
        self.write("notes.md", DENY_TERM.lower() + "\n")
        data = self.lint_json("--deny-file", str(deny))
        self.assertEqual(self.rules(data), {("notes.md", 1, "deny-term")})

    def test_missing_deny_file(self):
        self.assertEqual(self.lint()[0], 0)  # the default file is optional
        code, _, err = self.lint("--deny-file", str(self.root / "none.txt"))
        self.assertEqual(code, 2)
        self.assertIn("[deny-file-missing]", err)

    def test_tracked_deny_file_refuses(self):
        self.init_git()
        self.write(blp.DENY_FILE, DENY_TERM + "\n")
        git(self.root, "add", "-f", blp.DENY_FILE)
        self.write("notes.md", DENY_TERM + "\n")
        data = self.lint_json()
        self.assertEqual(data["exit_code"], 2)
        self.assertEqual(data["errors"], [{"path": blp.DENY_FILE, "line": 0,
                                           "rule": "deny-file-tracked"}])
        self.assertEqual(data["findings"], [])
        os.remove(self.root / blp.DENY_FILE)  # still in the index: still refused
        self.assertEqual(self.lint()[0], 2)

    def test_deny_file_must_be_ignored(self):
        self.init_git(ignore=False)
        self.write(blp.DENY_FILE, DENY_TERM + "\n")
        code, _, err = self.lint()
        self.assertEqual(code, 2)
        self.assertIn("[deny-file-not-ignored]", err)
        self.write(".gitignore", blp.DENY_FILE + "\n")
        self.assertEqual(self.lint()[0], 0)

    def test_symlinked_deny_file_is_refused(self):
        real = self.root.parent / "terms.txt"
        real.write_text(DENY_TERM + "\n", encoding="utf-8")
        try:
            os.symlink(real, self.root / blp.DENY_FILE)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        code, _, err = self.lint()
        self.assertEqual(code, 2)
        self.assertIn("[deny-file-invalid]", err)


class StagedTests(LintCase):
    def setUp(self):
        super().setUp()
        self.init_git()
        git(self.root, "add", "-A")

    def test_staged_reads_the_index_not_the_working_tree(self):
        self.write("notes.md", "clean\n")
        git(self.root, "add", "notes.md")
        self.write("notes.md", "clean\n" + EMAIL + "\n")  # unstaged change
        data = self.lint_json("--staged")
        self.assertEqual((data["exit_code"], data["mode"]), (0, "staged"))
        self.assertEqual(data["scanned"], 4)
        git(self.root, "add", "notes.md")
        self.write("notes.md", "clean\n")  # the working tree is clean again
        data = self.lint_json("--staged")
        self.assertEqual(self.rules(data), {("notes.md", 2, "privacy-email-address")})

    def test_incomplete_staged_reads_are_never_clean(self):
        git_read = blp._git
        for command in (["ls-files", "-s", "-z"], ["cat-file", "--batch"]):
            def incomplete(root, args, stdin=None, target=command):
                out = git_read(root, args, stdin)
                if args == target:
                    return b"" if args[0] == "ls-files" else out[:-2]
                return out

            with self.subTest(command=command), mock.patch.object(blp, "_git", incomplete):
                code, _, err = self.lint("--staged", "--fail-on-skip")
                self.assertEqual(code, 2)
                self.assertIn("git-failed", err)

    def test_staged_skips_symlinks_and_binaries(self):
        self.write("blob.bin", None, b"\0" + IPV4.encode())
        try:
            os.symlink("README.md", self.root / "link.md")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        git(self.root, "add", "blob.bin", "link.md")
        data = self.lint_json("--staged")
        self.assertEqual(data["exit_code"], 0)
        self.assertEqual((data["skipped"]["binary"], data["skipped"]["symlink"]), (1, 1))
        strict = self.lint_json("--staged", "--fail-on-skip")
        self.assertEqual((strict["ok"], strict["exit_code"]), (False, 1))
        self.assertEqual(strict["skipped"], data["skipped"])
        self.assertEqual(self.rules(strict), {("blob.bin", 0, "skipped-binary"),
                                              ("link.md", 0, "skipped-symlink")})

    def test_tracked_mode_lists_git_files_only(self):
        self.write("untracked.md", EMAIL + "\n")
        data = self.lint_json()
        self.assertEqual((data["exit_code"], data["mode"]), (0, "tracked"))
        git(self.root, "add", "untracked.md")
        self.assertEqual(self.lint_json()["exit_code"], 1)

    def test_pre_commit_hook(self):
        if shutil.which("sh") is None:
            self.skipTest("sh is not installed")
        for name in ("brain_lint_privacy.py", "brain_validate.py", "pre-commit-hook.sh"):
            shutil.copy(ROOT / "tools" / name, self.root / "tools" / name)
        shutil.copy(ROOT / blp.ALLOW_FILE, self.root / blp.ALLOW_FILE)
        shutil.copytree(ROOT / "schemas", self.root / "schemas")
        git(self.root, "add", "-A")
        hook = ["sh", str(self.root / "tools" / "pre-commit-hook.sh")]
        done = subprocess.run(hook, cwd=self.root, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.write("notes.md", IPV4 + "\n")
        git(self.root, "add", "notes.md")
        done = subprocess.run(hook, cwd=self.root / "tools", capture_output=True, text=True,
                              check=False)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertEqual(done.stdout, "notes.md:1: [privacy-ipv4-address]\n")
        self.assertNotIn(IPV4, done.stderr)


class AllowListTests(LintCase):
    def test_exact_count_allows(self):
        self.write("docs/spec.md", "a " + EMAIL + "\nb\nc " + EMAIL + "\n")
        self.write(blp.ALLOW_FILE, "# header\ndocs/spec.md privacy-email-address 2  # why\n")
        self.assertEqual(self.lint()[0], 0)

    def test_count_mismatch_allows_nothing(self):
        self.write("docs/spec.md", "a " + EMAIL + "\n")
        self.write(blp.ALLOW_FILE, "docs/spec.md privacy-email-address 2  # why\n")
        data = self.lint_json()
        self.assertEqual(self.rules(data), {("docs/spec.md", 1, "privacy-email-address"),
                                            (blp.ALLOW_FILE, 1, "allow-count")})

    def test_entry_covers_one_rule_in_one_file(self):
        self.write("docs/spec.md", EMAIL + "\n" + IPV4 + "\n")
        self.write("docs/other.md", EMAIL + "\n")
        self.write(blp.ALLOW_FILE, "docs/spec.md privacy-email-address 1  # why\n")
        data = self.lint_json()
        self.assertEqual(self.rules(data), {("docs/spec.md", 2, "privacy-ipv4-address"),
                                            ("docs/other.md", 1, "privacy-email-address")})

    def test_stale_entry_is_reported_in_a_full_scan(self):
        self.write(blp.ALLOW_FILE, "docs/gone.md privacy-email-address 1  # why\n")
        data = self.lint_json()
        self.assertEqual(self.rules(data), {(blp.ALLOW_FILE, 1, "allow-count")})
        self.assertEqual(self.lint_json(str(self.root / "README.md"))["exit_code"], 0)

    def test_malformed_entries_refuse(self):
        for entry in ("docs/a.md privacy-email-address 1",  # no reason
                      "docs/a.md deny-term 1  # never allowable",
                      "docs/a.md privacy-nope 1  # unknown rule",
                      "../a.md privacy-email-address 1  # outside",
                      "docs/a.md privacy-email-address 0  # zero",
                      "docs/a.md privacy-email-address  # no count"):
            with self.subTest(entry=entry):
                self.write(blp.ALLOW_FILE, entry + "\n")
                data = self.lint_json()
                self.assertEqual(data["errors"], [{"path": blp.ALLOW_FILE, "line": 1,
                                                   "rule": "allow-file-invalid"}])


class RepoTests(unittest.TestCase):
    def test_this_checkout_is_clean(self):
        # Without git the lint walks every file, so stray untracked files would count.
        if checkout_index_mode("tools/brain_lint_privacy.py") is None:
            self.skipTest("needs a git checkout to know which files are tracked")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = blp.main(["--root", str(ROOT)])
        self.assertEqual(code, 0, out.getvalue() + err.getvalue())

    def test_deny_file_is_git_ignored(self):
        self.assertIn(blp.DENY_FILE, (ROOT / ".gitignore").read_text(encoding="utf-8").split())

    def test_allow_list_entries_have_reasons(self):
        lines = (ROOT / blp.ALLOW_FILE).read_text(encoding="utf-8").splitlines()
        entries = [line for line in lines if line.strip() and not line.startswith("#")]
        self.assertLessEqual(len(entries), 8)
        for line in entries:
            with self.subTest(line=line):
                self.assertRegex(line, r"^\S+ privacy-[a-z0-9-]+ [1-9][0-9]*  # \S")

    def test_engine_is_shared_with_the_validator(self):
        self.assertIs(blp.bv, bv)
        self.assertEqual(blp.PRIVACY_RULES, {"privacy-" + p.name for p in bv.PRIVACY_PATTERNS})
        tree = ast.parse(LINTER.read_text(encoding="utf-8"))
        compiled = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                    and getattr(n.func, "attr", None) == "compile"]
        self.assertEqual(len(compiled), 1)  # only the allow-list path shape

    def test_hook_script(self):
        text = HOOK.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#!/bin/sh\n"))
        self.assertIn("python3 tools/brain_lint_privacy.py --staged", text)
        # The mode git records is what a clone gets; os.access() would fail on a
        # checkout under a noexec mount, so it is not used.
        mode = checkout_index_mode("tools/pre-commit-hook.sh")
        if mode is not None:
            self.assertEqual(mode, "100755")
        elif os.name == "posix":
            self.assertTrue(HOOK.stat().st_mode & 0o111)

    def test_rules_are_documented(self):
        source = LINTER.read_text(encoding="utf-8")
        rules = set(re.findall(r'\(\w+, \w+, "([a-z]+(?:-[a-z]+)*)"\)', source))
        rules |= set(blp.USAGE_MESSAGES) | {"deny-term"}
        self.assertGreaterEqual(len(rules), 12)
        privacy = (ROOT / "docs" / "privacy.md").read_text(encoding="utf-8")
        for rule in sorted(rules):
            with self.subTest(rule=rule):
                self.assertTrue("`" + rule + "`" in privacy, rule)
        for piece in ("ln -s ../../tools/pre-commit-hook.sh .git/hooks/pre-commit",
                      "core.hooksPath", blp.DENY_FILE, blp.ALLOW_FILE, "--staged"):
            self.assertTrue(piece in privacy, piece)


if __name__ == "__main__":
    unittest.main()
