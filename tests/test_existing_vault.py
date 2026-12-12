"""Synthetic checks for the opt-in existing-vault navigation audit."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import _util  # noqa: F401
import brain_validate as bv


class ExistingVaultTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def put(self, name, body=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        folder = name.split("/")[0]
        if folder in bv.CANONICAL_FOLDERS:
            body = ("---\ntitle: Alpha\ndate: 2026-01-05\ntype: project\n"
                    f"category: {folder}\naliases: [Beacon]\n---\n\n" + body)
        path.write_text(body, encoding="utf-8")
        return path

    def check_vault(self):
        return bv.validate_vault(self.root, profile="existing-vault")

    def run_cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = bv.main([str(self.root), *args])
        return status, stdout.getvalue(), stderr.getvalue()

    def test_profile_is_opt_in_and_keeps_defaults_strict(self):
        self.put("projects/alpha.md")
        self.put("Nav.md", "[[alpha]]")
        self.put("intake/invalid.md", "[[ignored]]")
        default = {f.rule for f in bv.validate_vault(self.root)}
        self.assertIn("broken-link", default)
        self.assertIn("config-missing", default)
        self.assertIn("intake-filename", default)
        self.assertEqual(self.check_vault(), [])
        rc, _, err = self.run_cli("--profile", "existing-vault", "--strict")
        self.assertEqual(rc, 0)
        self.assertIn("brain_lint_privacy.py", err)

    def test_exact_relative_unique_embed_fragment_display_unicode_and_code(self):
        self.put("projects/Caf\u00e9 plan.md")
        self.put("projects/next.md")
        self.put("people/other.md", "[[../projects/next|Next]] [[#One]]")
        self.put("projects/sub/note.md", "[[../next.md]]")
        self.put("Nav.md", "![[Cafe\u0301%20plan#One\\|Plan]] [[projects/next.md]] "
                 "[[next|Label]] `[[ignore]]` \\[[skip]]\n\n~~~\n[[code]]\n~~~")
        self.assertEqual(self.check_vault(), [])

    def test_exact_or_local_before_basename_and_never_guess_alias(self):
        self.put("projects/plan.md")
        self.put("people/plan.md")
        self.put("projects/next.md", "[[plan]]")
        self.put("Nav.md", "[[projects/plan]]\n[[plan]]\n[[Beacon]]\n[[missing/plan]]")
        found = [(f.line, f.rule) for f in self.check_vault()]
        self.assertEqual(found, [(2, "ambiguous-link"), (3, "broken-link"), (4, "broken-link")])

    def test_case_is_distinct_and_strict_promotes(self):
        self.put("people/alex.md")
        self.put("Nav.md", "[[Alex]] [[PEOPLE/alex.md]]")
        args = ("--profile", "existing-vault", "--format", "json")
        rc, out, _ = self.run_cli(*args)
        report = json.loads(out)
        self.assertEqual((rc, report["errors"], report["warnings"]), (0, 0, 2))
        self.assertEqual({f["rule"] for f in report["findings"]}, {"link-case"})
        self.assertIn("brain_lint_privacy.py", report["privacy"])
        strict_rc, out, _ = self.run_cli(*args, "--strict")
        self.assertEqual((strict_rc, json.loads(out)["errors"]), (1, 2))

    def test_excluded_sources_never_resolve_or_create_ambiguity(self):
        self.put("intake/plan.md", "[[ignore]]")
        self.put("projects/plan.md")
        self.put("raw/only.md", "[[ignore]]")
        self.put("templates/other.md", "[[ignore]]")
        self.put("_meta/notes/plan.md", "[[ignore]]")
        self.put("Nav.md", "[[plan]] [[only]] [[raw/only]] [[intake/plan]] "
                 "[[other]] [[_meta/notes/plan]]")
        self.assertEqual([f.rule for f in self.check_vault()], ["excluded-link"] * 5)

    def test_missing_link_does_not_echo_target(self):
        self.put("Nav.md", "[[withheld detail#heading|label]]")
        rc, output, _ = self.run_cli("--profile", "existing-vault", "--format", "json")
        self.assertEqual(rc, 1)
        self.assertNotIn("withheld", output)
        finding, = json.loads(output)["findings"]
        self.assertEqual((finding["path"], finding["line"]), ("Nav.md", 1))
        self.assertIn("#1", finding["message"])

    def test_missing_metadata_and_directory_only(self):
        note = self.put("projects/note.md")
        note.write_text("# Note", encoding="utf-8")
        self.assertEqual([f.rule for f in self.check_vault()], ["note-frontmatter"])
        with redirect_stderr(io.StringIO()):
            self.assertEqual(bv.main([str(note), "--profile", "existing-vault"]), 2)

    def test_symlink_never_supplies_a_match(self):
        self.put("Nav.md", "[[mirror]]")
        try:
            (self.root / "mirror.md").symlink_to("Nav.md")
        except OSError:
            self.skipTest("symlinks unavailable")
        self.assertEqual({f.rule for f in self.check_vault()}, {"symlink", "broken-link"})

    def test_meta_links_present_missing_and_relative_are_excluded(self):
        self.put("_meta/source.md", "[[missing]]")
        self.put("projects/a.md", "[[_meta/source]] [[../_meta/absent#Part]] [[_META/other]]")
        self.put("Nav.md", "[[_meta/not-present]] [[projects/absent]]")
        findings = self.check_vault()
        self.assertEqual([f.rule for f in findings if f.severity == "error"], ["broken-link"])
        self.assertEqual([f.rule for f in findings if f.severity == "warning"],
                         ["excluded-link"] * 4)

    def test_excluded_directories_are_outside_navigation_even_when_nested(self):
        for directory in bv.EXCLUDED_DIRS:
            self.put(f"projects/{directory}/only.md", "[[ignored]]")
        links = " ".join(f"[[projects/{part}/only]]" for part in bv.EXCLUDED_DIRS)
        self.put("Nav.md", links)
        self.assertEqual([f.rule for f in self.check_vault()],
                         ["excluded-link"] * len(bv.EXCLUDED_DIRS))
