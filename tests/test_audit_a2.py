"""Tests for the second audit: symlinks, config, code detection, claims, privacy."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

import _util  # noqa: F401
import brain_validate as bv
from brain_validate import (
    load_config,
    load_schema,
    scan_privacy,
    validate_intake_file,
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
SCHEMAS = {"intake": load_schema("intake"), "proposal": load_schema("proposal")}
OP_PATH = '"path": "projects/example-acme-website.md"'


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


def proposal_rules(text, config=CONFIG, vault_root=None):
    found = validate_proposal_file(PROPOSAL_NAME, text, SCHEMAS["proposal"], config, vault_root)
    return {f.rule for f in found}


def symlinks_supported():
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.symlink(tmp, os.path.join(tmp, "probe"))
        except (OSError, NotImplementedError):
            return False
    return True


@unittest.skipUnless(symlinks_supported(), "symlinks are not supported here")
class SymlinkTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.vault = Path(self._tmp.name, "vault")
        self.outside = Path(self._tmp.name, "outside")
        build(self.outside, {"secret.md": "outside\n", "dir/bad.md": "[[nowhere]]\n"})

    def test_vault_walk_reports_and_does_not_follow(self):
        build(self.vault, {"intake/" + INTAKE_NAME: INTAKE, "intake/proposals/.gitkeep": "",
                           "_meta/publisher-config.json": json.dumps(CONFIG),
                           "projects/real.md": "---\ntitle: R\ndate: 2026-01-05\ntype: project\n"
                                               "category: projects\n---\n"})
        os.symlink(self.outside / "secret.md", self.vault / "projects" / "link.md")
        os.symlink(self.outside / "dir", self.vault / "research")
        os.symlink(self.vault / "missing-target", self.vault / "broken.md")
        os.symlink(self.vault / "loop", self.vault / "loop")
        found = validate_vault(self.vault)
        self.assertEqual([(f.path, f.rule, f.severity) for f in found], [
            ("broken.md", "symlink", "error"),
            ("loop", "symlink", "error"),
            ("projects/link.md", "symlink", "error"),
            ("research", "symlink", "error"),
        ])
        self.assertEqual(run_cli(str(self.vault))[0], 1)

    def test_single_file_symlink(self):
        build(self.outside, {"intake/" + INTAKE_NAME: INTAKE})
        build(self.vault, {"intake/proposals/.gitkeep": ""})
        link = self.vault / "intake" / INTAKE_NAME
        os.symlink(self.outside / "intake" / INTAKE_NAME, link)
        code, out = run_cli(str(link))
        self.assertEqual(code, 1)
        self.assertIn("[symlink]", out)

    def test_source_event_symlink(self):
        build(self.outside, {INTAKE_NAME: INTAKE})
        build(self.vault, {"intake/proposals/" + PROPOSAL_NAME: PROPOSAL, ".brain-examples": ""})
        os.symlink(self.outside / INTAKE_NAME, self.vault / "intake" / INTAKE_NAME)
        found = {(f.path, f.rule) for f in validate_vault(self.vault)}
        self.assertEqual(found, {("intake/" + INTAKE_NAME, "symlink"),
                                 ("intake/proposals/" + PROPOSAL_NAME, "symlink")})

    def test_op_paths_through_symlinks(self):
        build(self.vault, {"intake/" + INTAKE_NAME: INTAKE})
        os.symlink(self.outside / "dir", self.vault / "projects")
        self.assertIn("op-symlink", proposal_rules(PROPOSAL, vault_root=self.vault))
        os.remove(self.vault / "projects")
        (self.vault / "projects").mkdir()
        os.symlink(self.outside / "secret.md", self.vault / "projects" / "example-acme-website.md")
        self.assertIn("op-symlink", proposal_rules(PROPOSAL, vault_root=self.vault))
        os.remove(self.vault / "projects" / "example-acme-website.md")
        self.assertEqual(proposal_rules(PROPOSAL, vault_root=self.vault), {"target-missing"})
        # "test" hashes to the fixture's expected_sha256, so a real target passes.
        (self.vault / "projects" / "example-acme-website.md").write_text("test", "utf-8")
        self.assertEqual(proposal_rules(PROPOSAL, vault_root=self.vault), set())


class ConfigTests(unittest.TestCase):
    def load(self, config_text):
        with tempfile.TemporaryDirectory() as root:
            build(root, {"_meta/publisher-config.json": config_text})
            return load_config(root)

    def test_bad_shapes_fail_closed(self):
        cases = [
            {"writable_roots": "projects/"},
            {"writable_roots": ["projects/", 1]},
            {"writable_roots": ["projects/"], "deny": "intake/"},
            {"writable_roots": ["projects/"], "deny": [""]},
            {"deny": ["intake/"]},
        ]
        for case in cases:
            with self.subTest(case=case):
                config, findings = self.load(json.dumps(case))
                self.assertEqual({f.rule for f in findings}, {"config-json"})
                self.assertEqual(config, {"writable_roots": [], "deny": []})
                self.assertIn("op-not-writable", proposal_rules(PROPOSAL, config=config))

    def test_valid_config_loads(self):
        config, findings = self.load(json.dumps(CONFIG))
        self.assertEqual((config, findings), (CONFIG, []))

    def test_empty_writable_roots_allows_nothing(self):
        config = {"writable_roots": [], "deny": []}
        for path in ("projects/a.md", "Current State.md"):
            with self.subTest(path=path):
                rules = {r for r, _ in bv._op_path_problems(path, config)}
                self.assertEqual(rules, {"op-not-writable"})

    def test_root_folder_matching(self):
        def rules(path):
            return {r for r, _ in bv._op_path_problems(path, CONFIG)}

        self.assertEqual(rules("projects"), {"op-not-writable"})
        self.assertEqual(rules("intake"), {"op-denied", "op-not-writable"})
        self.assertEqual(rules("Current State.md"), set())
        self.assertEqual(rules("Current State.md/x.md"), {"op-not-writable"})
        self.assertEqual(rules("projects/a.md"), set())


class ControlCharacterTests(unittest.TestCase):
    def test_validator_rejects(self):
        for char in ("\n", "\r", "\t", chr(27), chr(0)):
            with self.subTest(char=repr(char)):
                rules = {r for r, _ in bv._op_path_problems("projects/a" + char + "b.md", CONFIG)}
                self.assertIn("op-path", rules)

    def test_schema_rejects(self):
        defs = SCHEMAS["proposal"]["$defs"]
        for char in ("\n", "\r", chr(31), chr(127)):
            with self.subTest(char=repr(char)):
                op = {"op": "create_file", "path": "projects/a" + char + ".md",
                      "expected_sha256": None, "content": "x"}
                errors = validate_schema({"operations": [op]}, {"$ref": "#/$defs/operations"},
                                         defs=defs)
                self.assertIn("$.operations[0]: does not match any allowed shape", errors)
        ok = {"op": "create_file", "path": "projects/a b.md", "expected_sha256": None,
              "content": "x"}
        self.assertEqual(validate_schema({"operations": [ok]}, {"$ref": "#/$defs/operations"},
                                         defs=defs), [])


class CodeDetectionTests(unittest.TestCase):
    def test_indented_fences_in_intake(self):
        for fence in ("```", "~~~"):
            with self.subTest(fence=fence):
                body = "\n- item\n\n    " + fence + "\n    echo hi\n    " + fence + "\n"
                found = validate_intake_file(INTAKE_NAME, INTAKE + body, SCHEMAS["intake"])
                self.assertEqual([f.rule for f in found], ["no-code-blocks"])

    def test_links_in_code_are_skipped(self):
        # Reversed again in the PR #2 fix round: renderers show a fence inside a list
        # item as code, so links in it are skipped (in intake and proposals the fence
        # line itself is an ambiguous-fence finding).
        text = "\n".join([
            "- item",  # 1
            "",
            "    ```",  # 3 a fence inside the list item
            "    [[gone1]]",  # 4 code: skipped
            "    ```",
            "",
            "A paragraph.",  # 7
            "",
            "    [[gone2]] in an indented code block",  # 9
            "",
            "- another item",  # 11
            "",
            "    [[gone3]] is list content, still checked",  # 13
            "``[[gone4]]` has unmatched backtick runs",  # 14
            "`` a ` [[gone5]] `` is code",  # 15
        ])
        found = bv._link_findings("note.md", text, set())
        self.assertEqual([f.line for f in found], [13, 14])
        self.assertFalse(any("gone" in f.message for f in found))


class SingleFileTests(unittest.TestCase):
    def test_readme_in_proposals_is_not_a_proposal(self):
        with tempfile.TemporaryDirectory() as root:
            build(root, {"intake/proposals/README.md": "Proposals live here.\n"})
            self.assertEqual(run_cli(str(Path(root, "intake/proposals/README.md")))[0], 2)

    def test_non_utf8_proposal(self):
        with tempfile.TemporaryDirectory() as root:
            build(root, {"intake/proposals/" + PROPOSAL_NAME: b"---\nmode: \xff\n---\n"})
            code, out = run_cli(str(Path(root, "intake/proposals", PROPOSAL_NAME)))
        self.assertEqual(code, 1)
        self.assertIn("[encoding]", out)


class ClaimsTests(unittest.TestCase):
    SEPARATOR = "| --- | --- | --- | --- | --- | --- | --- |"

    def test_separator_row(self):
        cases = {
            "| --- | --- | --- | --- | --- | --- |": {"claims-table"},
            "| --- | --- | abc | --- | --- | --- | --- |": {"claims-table"},
            "| --- | --- | --- | --- | --- | --- | --- | --- |": {"claims-table"},
            "|:---|:---:|---:| --- | --- | --- | --- |": set(),
        }
        for separator, expected in cases.items():
            with self.subTest(separator=separator):
                self.assertEqual(proposal_rules(PROPOSAL.replace(self.SEPARATOR, separator)),
                                 expected)

    def test_required_cells(self):
        row_start = "| Launch waits on the contact form fix |"
        found = validate_proposal_file(
            PROPOSAL_NAME, PROPOSAL.replace(row_start, "|  |").replace("| apply |", "|  |"),
            SCHEMAS["proposal"], CONFIG,
        )
        self.assertEqual([(f.rule, f.severity, f.message) for f in found], [
            ("claims-empty-cell", "error", "required cell(s) empty: claim, disposition"),
        ])


class PrivacyTests(unittest.TestCase):
    def names(self, text):
        return {name for _, name in scan_privacy(text)}

    def test_secret_assignment_positives(self):
        for text in (
            "API_" + "KEY=abc12345xyz",
            "pass" + 'word = "hunter2hunter2"',
            '{"tok' + 'en": "a1b2c3d4e5f6"}',
            "api_" + "key: a1b2c3d4e5",
            "DB_" + "PASSWORD=letmein",
        ):
            with self.subTest(text=text):
                self.assertIn("secret-assignment", self.names(text))

    def test_secret_assignment_negatives(self):
        for text in (
            "Pass" + "word: stored in password manager",
            "Tok" + "en: rotated yesterday",
            "p" + "wd: /some/path",
            "pass" + "word: changed",
            "Secret: not written down anywhere",
        ):
            with self.subTest(text=text):
                self.assertEqual(scan_privacy(text), [])

    def test_hostname_false_positives(self):
        for text in (
            "threading" + ".local()",
            "config" + ".local" + ".yaml",
            "app" + ".internal" + ".json",
            "settings" + ".local" + ".json",
        ):
            with self.subTest(text=text):
                self.assertEqual(scan_privacy(text), [])
        self.assertIn("private-hostname", self.names("db." + "internal" + " is down"))


if __name__ == "__main__":
    unittest.main()
