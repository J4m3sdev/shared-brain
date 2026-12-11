"""Fix round D2: unreadable folders, intake walking, no-follow reads, single-file paths,
file system type errors."""

import contextlib
import hashlib
import io
import os
import tempfile
import unittest
from pathlib import Path

import _util  # noqa: F401
import brain_validate as bv
from brain_validate import load_config, validate_single_file, validate_vault
from test_audit_c1 import (
    INTAKE,
    INTAKE_NAME,
    PROPOSAL,
    PROPOSAL_NAME,
    SHA,
    build,
    with_ops,
)

ROOT = Path(__file__).resolve().parent.parent
CONFIG = (ROOT / "vault-template/_meta/publisher-config.json").read_text(encoding="utf-8")
EMAIL = "sam" + "@" + "example" + ".test"
POSIX_USER = os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() != 0
NEEDS_PERMISSIONS = unittest.skipUnless(POSIX_USER, "needs POSIX permissions and a non-root user")


PROJECT = ("---\ntitle: x\ndate: 2026-01-15\ntype: project\ncategory: projects\n---\n\n"
           "## Sources and history\n")
# The fixture proposal with expected_sha256 pointing at PROJECT, so a full vault passes.
LIVE_PROPOSAL = PROPOSAL.replace(SHA, hashlib.sha256(PROJECT.encode("utf-8")).hexdigest())


def base_files():
    return {"_meta/publisher-config.json": CONFIG,
            "intake/" + INTAKE_NAME: INTAKE,
            "intake/proposals/" + PROPOSAL_NAME: LIVE_PROPOSAL,
            "projects/example-acme-website.md": PROJECT}


def run_main(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = bv.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def keyed(found):
    return {(f.path, f.rule, f.severity) for f in found}


def op_block(path):
    return with_ops('{"operations": [\n  {"op": "create_file", "path": "' + path
                    + '", "expected_sha256": null, "content": "x"}\n]}')


@contextlib.contextmanager
def vault(files):
    with tempfile.TemporaryDirectory() as root:
        build(root, files)
        try:
            yield root
        finally:
            for folder, dirs, _ in os.walk(root):
                for d in dirs:
                    os.chmod(os.path.join(folder, d), 0o755)
            os.chmod(root, 0o755)


@contextlib.contextmanager
def working_dir(path, pwd):
    old_cwd, old_pwd = os.getcwd(), os.environ.get("PWD")
    os.chdir(path)
    if pwd is None:
        os.environ.pop("PWD", None)
    else:
        os.environ["PWD"] = pwd
    try:
        yield
    finally:
        os.chdir(old_cwd)
        if old_pwd is None:
            os.environ.pop("PWD", None)
        else:
            os.environ["PWD"] = old_pwd


# ---------------------------------------------------------------- item 1

@NEEDS_PERMISSIONS
class UnreadableTests(unittest.TestCase):
    def test_unreadable_intake(self):
        files = base_files()
        files["projects/a.md"] = "---\ntitle: x\ndate: 2026-01-15\ntype: project\n" \
                                 "category: projects\n---\n\n[[gone]]\n"
        with vault(files) as root:
            os.chmod(os.path.join(root, "intake"), 0)
            found = keyed(validate_vault(root))
            self.assertIn(("intake", "unreadable", "error"), found)
            self.assertIn(("projects/a.md", "broken-link", "error"), found)  # sibling checked
            for flags in ((), ("--strict",)):
                with self.subTest(flags=flags):
                    self.assertEqual(run_main(root, *flags)[0], 1)

    def test_unreadable_nested_folder(self):
        files = base_files()
        files["intake/" + INTAKE_NAME] = INTAKE + "\nmail " + EMAIL + "\n"
        with vault(files) as root:
            os.chmod(os.path.join(root, "intake", "proposals"), 0)
            found = keyed(validate_vault(root))
            self.assertIn(("intake/proposals", "unreadable", "error"), found)
            self.assertIn(("intake/" + INTAKE_NAME, "privacy-email-address", "error"), found)
            self.assertEqual(run_main(root)[0], 1)

    def test_unlistable_root(self):
        with vault(base_files()) as root:
            os.chmod(root, 0o311)
            self.assertIn((".", "unreadable", "error"), keyed(validate_vault(root)))
            code, out, _ = run_main(root)
            self.assertEqual(code, 1)
            self.assertIn(".: [unreadable]", out.replace(":1:", ":"))  # vault-relative
            self.assertNotIn(root, out)

    def test_unreadable_file_is_an_error(self):
        with vault(base_files()) as root:
            os.chmod(os.path.join(root, "intake", INTAKE_NAME), 0)
            try:
                found = keyed(validate_vault(root))
            finally:
                os.chmod(os.path.join(root, "intake", INTAKE_NAME), 0o644)
            self.assertIn(("intake/" + INTAKE_NAME, "file-error", "error"), found)


# ---------------------------------------------------------------- item 2

class IntakeWalkTests(unittest.TestCase):
    def check(self, extra):
        files = base_files()
        files.update(extra)
        with vault(files) as root:
            return keyed(validate_vault(root))

    def test_root_skip_dirs_only_at_root(self):
        found = self.check({".obsidian/x.md": "mail " + EMAIL,
                            "intake/.obsidian/x.md": "mail " + EMAIL,
                            "intake/proposals/.trash/y.md": "mail " + EMAIL})
        self.assertFalse({f for f in found if f[0].startswith(".obsidian")})
        for folder in ("intake/.obsidian", "intake/proposals/.trash"):
            with self.subTest(folder=folder):
                self.assertIn((folder, "intake-layout", "warning"), found)
        for rel in ("intake/.obsidian/x.md", "intake/proposals/.trash/y.md"):
            with self.subTest(rel=rel):
                self.assertIn((rel, "intake-layout", "warning"), found)
                self.assertIn((rel, "privacy-email-address", "error"), found)
                self.assertIn((rel, "intake-filename", "error"), found)

    def test_non_markdown_is_layout_and_strict_error(self):
        files = base_files()
        files["intake/notes.txt"] = "x"
        with vault(files) as root:
            self.assertIn(("intake/notes.txt", "intake-layout", "warning"),
                          keyed(validate_vault(root)))
            self.assertEqual(run_main(root)[0], 0)
            self.assertEqual(run_main(root, "--strict")[0], 1)

    def test_gitkeep(self):
        found = self.check({"intake/.gitkeep": "", "intake/proposals/.gitkeep": ""})
        self.assertFalse({f for f in found if ".gitkeep" in f[0]})
        found = self.check({"intake/.gitkeep": "mail " + EMAIL,
                            "intake/proposals/.gitkeep": "x"})
        self.assertIn(("intake/.gitkeep", "intake-layout", "warning"), found)
        self.assertIn(("intake/.gitkeep", "privacy-email-address", "error"), found)
        self.assertIn(("intake/proposals/.gitkeep", "intake-layout", "warning"), found)

    def test_admin_markdown_is_privacy_scanned(self):
        admin = ("intake/README.md", "intake/RECEIPTS.md", "intake/proposals/README.md")
        found = self.check({rel: "# Notes\n\nmail " + EMAIL + "\n" for rel in admin})
        for rel in admin:
            with self.subTest(rel=rel):
                self.assertEqual({f for f in found if f[0] == rel},
                                 {(rel, "privacy-email-address", "error")})

    def test_case_insensitive_intake(self):
        with vault({"Intake/" + INTAKE_NAME: INTAKE + "\nmail " + EMAIL + "\n",
                    "Intake/proposals/.gitkeep": "", ".brain-examples": ""}) as root:
            found = keyed(validate_vault(root))
            self.assertIn(("Intake", "case-conflict", "error"), found)
            self.assertIn(("Intake/" + INTAKE_NAME, "privacy-email-address", "error"), found)
            # Slice 3 (N10): examples mode needs the exact lowercase 'intake' folder,
            # so this is a real vault (and gets config-missing too).
            self.assertFalse(bv.is_examples_root(root))
            self.assertIn(("_meta/publisher-config.json", "config-missing", "error"), found)

    def test_entries_differing_only_by_case(self):
        with vault({"projects/A.md": "---\ntitle: x\ndate: 2026-01-15\ntype: p\n"
                    "category: projects\n---\n"}) as root:
            try:
                Path(root, "projects", "a.md").write_text(Path(root, "projects", "A.md")
                                                          .read_text("utf-8"), "utf-8")
            except OSError:
                self.skipTest("cannot create both names")
            if len(os.listdir(os.path.join(root, "projects"))) != 2:
                self.skipTest("case-insensitive file system")
            found = keyed(validate_vault(root))
            self.assertIn(("projects/A.md", "case-conflict", "error"), found)
            self.assertIn(("projects/a.md", "case-conflict", "error"), found)


# ---------------------------------------------------------------- item 3

@unittest.skipUnless(hasattr(os, "symlink") and os.name == "posix", "needs POSIX symlinks")
class NoFollowReadTests(unittest.TestCase):
    def test_flags(self):
        for name in ("O_NOFOLLOW", "O_CLOEXEC", "O_NONBLOCK"):
            with self.subTest(flag=name):
                if hasattr(os, name):
                    self.assertTrue(bv._READ_FLAGS & getattr(os, name))

    def test_read_refuses_links_and_specials(self):
        with vault({"real/a.md": "x", "intake/.gitkeep": ""}) as root:
            os.symlink(os.path.join(root, "real", "a.md"), os.path.join(root, "link.md"))
            os.symlink(os.path.join(root, "real"), os.path.join(root, "linkdir"))
            self.assertEqual(bv._read_nofollow("real/a.md", root), (b"x", None))
            self.assertEqual(bv._read_nofollow("link.md", root), (None, "symlink"))
            self.assertEqual(bv._read_nofollow("linkdir/a.md", root), (None, "symlink"))
            self.assertEqual(bv._read_nofollow("real", root), (None, "not-regular"))
            self.assertEqual(bv._read_nofollow(os.path.join(root, "link.md")),
                             (None, "symlink"))

    def test_swap_after_walk_fails_closed(self):
        files = base_files()
        with vault(files) as root:
            stale = bv._walk_vault(root)
            outside = os.path.join(root, "outside")
            os.mkdir(outside)
            Path(outside, "secret.md").write_text("mail " + EMAIL + "\n", encoding="utf-8")
            note = os.path.join(root, "intake", INTAKE_NAME)
            os.remove(note)
            os.symlink(os.path.join(outside, "secret.md"), note)
            proposals = os.path.join(root, "intake", "proposals")
            os.rename(proposals, os.path.join(root, "moved"))
            Path(root, "moved", PROPOSAL_NAME).write_text("mail " + EMAIL + "\n", "utf-8")
            os.symlink(os.path.join(root, "moved"), proposals)
            original = bv._walk_vault
            bv._walk_vault = lambda _root: stale
            try:
                found = validate_vault(root)
            finally:
                bv._walk_vault = original
            by_path = {}
            for f in found:
                by_path.setdefault(f.path, set()).add(f.rule)
            self.assertEqual(by_path.get("intake/" + INTAKE_NAME), {"symlink"})
            self.assertEqual(by_path.get("intake/proposals/" + PROPOSAL_NAME), {"symlink"})

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs mkfifo")
    def test_fifo_is_not_read(self):
        with vault(base_files()) as root:
            os.mkfifo(os.path.join(root, "intake", "pipe.md"))
            found = keyed(validate_vault(root))  # must not block
            self.assertIn(("intake/pipe.md", "file-error", "error"), found)


# ---------------------------------------------------------------- item 4

class SingleFileTests(unittest.TestCase):
    def rows(self, found):
        return [(f.rule, f.line, f.message) for f in found]

    def test_dotdot_equals_plain(self):
        files = base_files()
        files["intake/proposals/" + PROPOSAL_NAME] = op_block("_meta/x.md")
        for config in (CONFIG, "{"):
            files["_meta/publisher-config.json"] = config
            with self.subTest(config=config[:5]), vault(files) as root:
                plain = os.path.join(root, "intake", "proposals", PROPOSAL_NAME)
                dotted = os.path.join(root, "intake", "proposals", "..", "proposals", ".",
                                      PROPOSAL_NAME)
                a, b = validate_single_file(plain), validate_single_file(dotted)
                self.assertEqual(self.rows(a), self.rows(b))
                self.assertTrue(a)
                self.assertEqual([f.path for f in a if f.path != plain],
                                 [f.path for f in b if f.path != dotted])

    @unittest.skipUnless(hasattr(os, "symlink") and os.name == "posix", "needs symlinks")
    def test_symlinked_intake_from_inside_with_pwd(self):
        with vault({"store/intake/" + INTAKE_NAME: INTAKE}) as root:
            os.symlink(os.path.join(root, "store", "intake"), os.path.join(root, "intake"))
            logical = os.path.join(root, "intake")
            with working_dir(logical, logical):
                found = validate_single_file(INTAKE_NAME)
            self.assertEqual([(f.path, f.rule) for f in found], [("intake", "symlink")])
            # Without PWD the working folder is only known resolved: documented limit.
            with working_dir(logical, None):
                self.assertEqual(validate_single_file(INTAKE_NAME), [])

    @unittest.skipUnless(hasattr(os, "symlink") and os.name == "posix", "needs symlinks")
    def test_links_above_the_root_are_ignored(self):
        with tempfile.TemporaryDirectory() as top:
            build(os.path.join(top, "real", "vault"), {"intake/" + INTAKE_NAME: INTAKE})
            os.symlink(os.path.join(top, "real"), os.path.join(top, "link"))
            path = os.path.join(top, "link", "vault", "intake", INTAKE_NAME)
            self.assertEqual(validate_single_file(path), [])
            os.symlink(os.path.join(top, "real", "vault"), os.path.join(top, "vlink"))
            path = os.path.join(top, "vlink", "intake", INTAKE_NAME)
            self.assertEqual([f.rule for f in validate_single_file(path)], ["symlink"])

    def test_config_paths_are_relative_to_the_root_as_given(self):
        files = base_files()
        files["_meta/publisher-config.json"] = "{"
        with vault(files) as root:
            # Every finding path is vault-relative, however the file was named.
            expected = "_meta/publisher-config.json"
            cases = [(root, os.path.join("intake", "proposals", PROPOSAL_NAME), expected),
                     (os.path.join(root, "intake", "proposals"), PROPOSAL_NAME, expected),
                     (os.path.dirname(root), os.path.join(os.path.basename(root), "intake",
                                                          "proposals", PROPOSAL_NAME),
                      expected)]
            for cwd, arg, expected in cases:
                with self.subTest(arg=arg), working_dir(cwd, None):
                    code, out, _ = run_main(arg)
                    self.assertEqual(code, 1)
                    self.assertIn(expected + ":1: [config-json]", out)
                    self.assertNotIn(os.path.dirname(root), out)


# ---------------------------------------------------------------- item 5

class FileSystemTypeTests(unittest.TestCase):
    def test_meta_is_a_file(self):
        files = base_files()
        del files["_meta/publisher-config.json"]
        files["_meta"] = "not a folder"
        with vault(files) as root:
            config, found = load_config(root)
            self.assertEqual(config, {"writable_roots": [], "deny": []})
            self.assertEqual([f.rule for f in found], ["config-json"])

    @NEEDS_PERMISSIONS
    def test_config_lookup_error_fails_closed(self):
        with vault(base_files()) as root:
            os.chmod(os.path.join(root, "_meta"), 0)
            config, found = load_config(root)
            self.assertEqual(config, {"writable_roots": [], "deny": []})
            self.assertEqual([f.rule for f in found], ["config-json"])

    def test_op_targets(self):
        cases = {"projects/sub": "op-target-not-file",
                 "projects/example-acme-website.md/x.md": "op-path",
                 "projects/new-note.md": None}
        for target, rule in cases.items():
            files = base_files()
            files["projects/sub/.gitkeep"] = ""
            files["intake/proposals/" + PROPOSAL_NAME] = op_block(target)
            with self.subTest(target=target), vault(files) as root:
                rules = {f.rule for f in validate_vault(root)
                         if f.path.startswith("intake/proposals/")}
                if rule is None:
                    self.assertEqual(rules, set())
                else:
                    self.assertIn(rule, rules)


if __name__ == "__main__":
    unittest.main()
