"""Tests for audit round 3, part C2: fail-closed config, CLI symlinks, intake layout."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

import _util  # noqa: F401
import brain_validate as bv
from brain_validate import is_examples_root, load_config, validate_single_file, validate_vault

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).parent / "fixtures"
PROPOSAL_NAME = "2026-01-15-acme-website-status.md"
PROPOSAL = (FIX / "proposals" / PROPOSAL_NAME).read_text(encoding="utf-8")
INTAKE_NAME = "2026-01-15-0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f-coder.md"
INTAKE = (FIX / "intake" / INTAKE_NAME).read_text(encoding="utf-8")
CONFIG_TEXT = (ROOT / "vault-template/_meta/publisher-config.json").read_text("utf-8")
CLOSED = {"writable_roots": [], "deny": []}


def build(root, files):
    for rel, data in files.items():
        path = Path(root, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))


def run_cli(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = bv.main([str(a) for a in argv])
    return code, out.getvalue()


def symlinks_supported():
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.symlink(tmp, os.path.join(tmp, "probe"))
        except (OSError, NotImplementedError):
            return False
    return True


needs_symlinks = unittest.skipUnless(symlinks_supported(), "symlinks are not supported here")


class TempDirCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.vault = self.tmp / "vault"
        self.vault.mkdir()


class ConfigFailsClosedTests(TempDirCase):
    def load_with(self, data):
        build(self.vault, {"_meta/publisher-config.json": data})
        return load_config(self.vault)

    def test_missing_config(self):
        self.assertEqual(load_config(self.vault), (None, []))

    def test_broken_inputs(self):
        cases = {
            "broken JSON": ("{\n  \"deny\": [,]\n}\n", 2),
            "not an object": ("[]", 1),
            "not UTF-8": (b"\xff\xfe{}", 1),
            "too deep": ("[\n" * 100000 + "]\n" * 100000, 1),
        }
        for label, (data, line) in cases.items():
            with self.subTest(label=label):
                config, findings = self.load_with(data)
                self.assertEqual(config, CLOSED)
                self.assertEqual([(f.rule, f.line) for f in findings], [("config-json", line)])

    def test_config_is_a_folder(self):
        (self.vault / "_meta" / "publisher-config.json").mkdir(parents=True)
        config, findings = load_config(self.vault)
        self.assertEqual((config, [f.rule for f in findings]), (CLOSED, ["config-json"]))

    def test_fail_closed_blocks_operations(self):
        build(self.vault, {"_meta/publisher-config.json": "[]", "intake/" + INTAKE_NAME: INTAKE,
                           "intake/proposals/" + PROPOSAL_NAME: PROPOSAL})
        rules = {f.rule for f in validate_vault(self.vault)}
        self.assertEqual(rules, {"config-json", "op-not-writable"})


@needs_symlinks
class ConfigSymlinkTests(TempDirCase):
    def setUp(self):
        super().setUp()
        build(self.tmp / "outside", {"publisher-config.json": CONFIG_TEXT})

    def check(self, expected_path):
        config, findings = load_config(self.vault)
        self.assertEqual(config, CLOSED)
        self.assertEqual([(f.path, f.rule) for f in findings], [(expected_path, "symlink")])
        vault_findings = [(f.path, f.rule) for f in validate_vault(self.vault)]
        self.assertEqual(vault_findings.count((expected_path, "symlink")), 1)

    def test_symlinked_config_file(self):
        (self.vault / "_meta").mkdir()
        os.symlink(self.tmp / "outside" / "publisher-config.json",
                   self.vault / "_meta" / "publisher-config.json")
        self.check("_meta/publisher-config.json")

    def test_symlinked_meta_folder(self):
        os.symlink(self.tmp / "outside", self.vault / "_meta")
        self.check("_meta")

    def test_broken_symlink(self):
        (self.vault / "_meta").mkdir()
        os.symlink(self.tmp / "nowhere.json", self.vault / "_meta" / "publisher-config.json")
        self.check("_meta/publisher-config.json")


@needs_symlinks
class CliSymlinkTests(TempDirCase):
    def assert_symlink_only(self, target):
        code, out = run_cli(target)
        self.assertEqual(code, 1)
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertIn("[symlink]", out)

    def test_symlinked_targets(self):
        build(self.vault, {"a.md": "[[gone]]\n", "intake/" + INTAKE_NAME: INTAKE})
        os.symlink(self.vault, self.tmp / "vault-link")
        os.symlink(self.vault / "intake" / INTAKE_NAME, self.tmp / "file-link.md")
        os.symlink(self.tmp / "nowhere", self.tmp / "broken-link")
        os.symlink(self.tmp / "loop", self.tmp / "loop")
        for name in ("vault-link", "file-link.md", "broken-link", "loop"):
            with self.subTest(name=name):
                self.assert_symlink_only(self.tmp / name)

    def test_symlinked_parent_folders(self):
        build(self.tmp / "real", {"intake/" + INTAKE_NAME: INTAKE,
                                  "proposals/" + PROPOSAL_NAME: PROPOSAL})
        os.symlink(self.tmp / "real" / "intake", self.vault / "intake")
        self.assert_symlink_only(self.vault / "intake" / INTAKE_NAME)
        other = self.tmp / "other"
        (other / "intake").mkdir(parents=True)
        os.symlink(self.tmp / "real" / "proposals", other / "intake" / "proposals")
        self.assert_symlink_only(other / "intake" / "proposals" / PROPOSAL_NAME)

    def test_examples_root_does_not_follow(self):
        build(self.tmp / "real", {"proposals/.gitkeep": "", "notes/x.md": ""})
        (self.vault / "intake").mkdir()
        os.symlink(self.tmp / "real" / "proposals", self.vault / "intake" / "proposals")
        self.assertFalse(is_examples_root(self.vault))
        examples = self.tmp / "examples"
        build(examples, {"intake/proposals/.gitkeep": "", ".brain-examples": ""})
        self.assertTrue(is_examples_root(examples))
        # Reversed in the PR #2 fix round: any symlink at the root means a real vault.
        os.symlink(self.tmp / "real" / "notes", examples / "notes")
        self.assertFalse(is_examples_root(examples))


class IntakeLayoutTests(TempDirCase):
    def test_non_markdown_files_under_intake(self):
        build(self.vault, {"intake/dump.txt": "raw log\n", "intake/proposals/x.json": "{}",
                           "_meta/publisher-config.json": '{"writable_roots": []}',
                           "intake/.gitkeep": "", "intake/proposals/.gitkeep": "",
                           "projects/diagram.png": b"\x89PNG"})
        found = [(f.path, f.rule, f.severity) for f in validate_vault(self.vault)]
        self.assertEqual(found, [("intake/dump.txt", "intake-layout", "warning"),
                                 ("intake/proposals/x.json", "intake-layout", "warning")])
        self.assertEqual(run_cli(self.vault)[0], 0)
        self.assertEqual(run_cli(self.vault, "--strict")[0], 1)


class SingleFileConfigPathTests(TempDirCase):
    def test_config_findings_are_prefixed(self):
        build(self.vault, {"_meta/publisher-config.json": json.dumps({"deny": []}),
                           "intake/" + INTAKE_NAME: INTAKE,
                           "intake/proposals/" + PROPOSAL_NAME: PROPOSAL})
        found = validate_single_file(self.vault / "intake" / "proposals" / PROPOSAL_NAME)
        config_paths = {f.path for f in found if f.rule == "config-json"}
        # vault-relative, like every finding path (the folders above are never shown)
        self.assertEqual(config_paths, {"_meta/publisher-config.json"})


if __name__ == "__main__":
    unittest.main()
