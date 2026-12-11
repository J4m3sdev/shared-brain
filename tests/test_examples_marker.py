"""PR #2 fix round F2: examples mode needs an explicit marker, and agent instruction files
are reserved targets at any depth."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path

import _util  # noqa: F401
from brain_validate import (
    EXAMPLES_MARKER,
    is_examples_root,
    validate_single_file,
    validate_vault,
)
from test_audit_c1 import INTAKE, INTAKE_NAME, PROPOSAL_NAME, build
from test_audit_d3 import TARGET, full_vault, live, op, ops, proposal_findings, rules_of

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "examples" / "vault-sample"
SAMPLE_PROPOSAL = "intake/proposals/2026-01-16-acme-website-launch-status.md"
STALE = live(ops(op("append_under_heading", TARGET)), "not the target\n")


def examples_files(**extra):
    files = {"intake/" + INTAKE_NAME: INTAKE, "intake/proposals/" + PROPOSAL_NAME: STALE,
             EXAMPLES_MARKER: ""}
    files.update(extra)
    return files


class MarkerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name

    def check(self, files):
        build(self.root, files)
        return is_examples_root(self.root), rules_of(validate_vault(self.root))

    def test_marker_and_intake_only_is_examples(self):
        self.assertEqual(self.check(examples_files(**{"README.md": "# Examples\n"})),
                         (True, set()))

    def test_without_marker_is_a_real_vault(self):
        files = examples_files(**{"Current State.md": "# Current State\n"})
        del files[EXAMPLES_MARKER]
        examples, found = self.check(files)
        self.assertFalse(examples)
        self.assertIn("config-missing", found)
        self.assertIn("op-not-writable", found)

    def test_marker_with_other_root_entries_is_a_real_vault(self):
        for extra in ({"Current State.md": "# Current State\n"}, {"AGENTS.md": "# Agents\n"},
                      {"projects/a.md": "x\n"}, {"notes.txt": "x\n"}):
            with self.subTest(extra=list(extra)), tempfile.TemporaryDirectory() as root:
                build(root, examples_files(**extra))
                self.assertFalse(is_examples_root(root))
                self.assertIn("config-missing", rules_of(validate_vault(root)))

    @unittest.skipIf(os.name == "nt", "symlinks behave differently on Windows")
    def test_symlinks_at_the_root_disqualify(self):
        build(self.root, examples_files())
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside)
        os.symlink(outside, os.path.join(self.root, "notes"))
        self.assertFalse(is_examples_root(self.root))
        self.assertIn("config-missing", rules_of(validate_vault(self.root)))
        os.remove(os.path.join(self.root, "notes"))
        os.remove(os.path.join(self.root, EXAMPLES_MARKER))
        os.symlink(os.path.join(outside, "marker"), os.path.join(self.root, EXAMPLES_MARKER))
        Path(outside, "marker").write_text("", encoding="utf-8")
        self.assertFalse(is_examples_root(self.root))

    def test_marker_must_be_a_file(self):
        files = examples_files()
        del files[EXAMPLES_MARKER]
        build(self.root, files)
        os.mkdir(os.path.join(self.root, EXAMPLES_MARKER))
        self.assertFalse(is_examples_root(self.root))

    def test_sample_and_single_file(self):
        self.assertTrue((SAMPLE / EXAMPLES_MARKER).is_file())
        self.assertEqual(validate_vault(SAMPLE), [])
        self.assertEqual(validate_single_file(SAMPLE / SAMPLE_PROPOSAL), [])
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp, "vault")
            shutil.copytree(SAMPLE, copy)
            (copy / EXAMPLES_MARKER).unlink()
            single = rules_of(validate_single_file(copy / SAMPLE_PROPOSAL))
            self.assertIn("config-missing", single)


class InstructionFileTests(unittest.TestCase):
    def test_instruction_files_denied_at_any_depth(self):
        for path in ("projects/foo/AGENTS.md", "projects/claude.md", "research/x/GEMINI.md",
                     "playbooks/SKILL.md", "projects/copilot-instructions.md",
                     "decisions/Conventions.md", "projects/a/.cursorrules",
                     "projects/.windsurfrules"):
            with self.subTest(path=path):
                found = rules_of(proposal_findings(full_vault(ops(op("create_file", path)))))
                self.assertIn("op-denied", found)

    def test_similar_names_are_allowed(self):
        for path in ("projects/agents-notes.md", "projects/skills.md", "research/claude-md.md"):
            with self.subTest(path=path):
                self.assertEqual(proposal_findings(full_vault(ops(op("create_file", path)))),
                                 [])


if __name__ == "__main__":
    unittest.main()
