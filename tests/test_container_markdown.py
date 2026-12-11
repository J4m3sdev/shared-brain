"""PR #2 fix round F1: Markdown containers (lists, blockquotes, numbered items, indented
code) cannot hide HTML, fences, claims or operations from the validator."""

import contextlib
import io
import shutil
import tempfile
import unittest
from pathlib import Path

import _util  # noqa: F401
import brain_validate as bv
from brain_validate import validate_intake_file, validate_vault
from test_audit_c1 import INTAKE, INTAKE_NAME, SCHEMAS

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "examples" / "vault-sample"
REL = "intake/proposals/2026-01-16-acme-website-launch-status.md"
BASE = (SAMPLE / REL).read_text(encoding="utf-8")
OPS = "## Operations\n"
CLAIMS_END = "\n\n## Operations"
MARK = "zqxmarker"
CONTAINERS = ("- ", "> ", "1. ")


def findings(text):
    """Findings for the sample vault with the launch-status proposal replaced by text."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp, "vault")
        shutil.copytree(SAMPLE, root)
        (root / REL).write_text(text, encoding="utf-8")
        return validate_vault(root)


def rules(text):
    return {f.rule for f in findings(text)}


def before_ops(extra):
    return BASE.replace(OPS, extra + "\n\n" + OPS)


def after_claims(extra):
    return BASE.replace(CLAIMS_END, "\n\n" + extra + CLAIMS_END)


class BaseTests(unittest.TestCase):
    def test_base_passes(self):
        self.assertEqual(findings(BASE), [])


class HtmlAnywhereTests(unittest.TestCase):
    def assert_html(self, text, lines):
        found = findings(text)
        self.assertEqual({f.rule for f in found}, {"html-block"})
        self.assertEqual({f.line for f in found}, lines)
        self.assertTrue(all(f.severity == "error" and MARK not in f.message for f in found))

    def test_style_wrapper_in_containers(self):
        for prefix in CONTAINERS:
            with self.subTest(prefix=prefix):
                text = before_ops(prefix + "<style>").rstrip("\n") + "\nx </style> " + MARK + "\n"
                lines = text.split("\n")
                self.assertTrue(lines[-2].startswith("x </style>"))
                self.assert_html(text, {lines.index(prefix + "<style>") + 1, len(lines) - 1})

    def test_numbered_div_and_mid_line_tags(self):
        for snippet in ("1. <div hidden>", "> <div hidden>", "Some text </style> " + MARK,
                        "A <b>bold</b> word", "- item <script>"):
            with self.subTest(snippet=snippet):
                text = before_ops(snippet)
                self.assert_html(text, {text.split("\n").index(snippet) + 1})

    def test_autolinks_are_allowed(self):
        link = "<https://www.example.test/launch>"
        for snippet in (link, "See " + link + " for the plan.", "- " + link):
            with self.subTest(snippet=snippet):
                self.assertEqual(findings(before_ops(snippet)), [])

    def test_email_autolink_is_privacy_not_html(self):
        email = "alex" + "@" + "example" + ".test"
        self.assertEqual(rules(before_ops("Mail <" + email + "> today.")),
                         {"privacy-email-address"})

    def test_code_may_hold_tags(self):
        self.assertEqual(findings(before_ops("Use `<style>` and ``</div>`` in prose.")), [])
        self.assertEqual(findings(before_ops("```text\n<style>\n<!-- x -->\n```")), [])


class AmbiguousFenceTests(unittest.TestCase):
    def test_operations_fence_inside_containers(self):
        real = BASE[BASE.index("```json"):BASE.rindex("```") + 3]
        for prefix in CONTAINERS:
            nested = "\n".join(prefix.ljust(4) + line if prefix != "- " else "    " + line
                               for line in real.split("\n"))
            if prefix == "- ":
                nested = "- operations:\n\n" + nested
            with self.subTest(prefix=prefix):
                found = rules(BASE.replace(real, nested))
                self.assertIn("ambiguous-fence", found)
                self.assertIn("operations-block", found)

    def test_fence_in_blockquote_or_list_elsewhere(self):
        for snippet in ("> ```\n> " + MARK + "\n> ```", "- ```\n  " + MARK + "\n  ```",
                        "1. ~~~\n   " + MARK + "\n   ~~~", "- item\n\n    ```\n    x\n    ```"):
            with self.subTest(snippet=snippet):
                found = findings(before_ops(snippet))
                # A 0-3 space closer inside a list opens a recognized fence that swallows
                # the rest; that fails closed (missing-section) on top of ambiguous-fence.
                self.assertIn("ambiguous-fence", {f.rule for f in found})
                self.assertLessEqual({f.rule for f in found},
                                     {"ambiguous-fence", "missing-section"})
                self.assertTrue(all(MARK not in f.message for f in found))

    def test_intake_gets_warnings(self):
        for body in ("\n- <style>\nhidden\n</style>\n", "\n> ```\n> x\n> ```\n"):
            with self.subTest(body=body):
                found = validate_intake_file(INTAKE_NAME, INTAKE + body, SCHEMAS["intake"])
                self.assertTrue(found)
                self.assertEqual({f.severity for f in found}, {"warning"})
                self.assertLessEqual({f.rule for f in found}, {"html-block", "ambiguous-fence"})


class ClaimsTableTests(unittest.TestCase):
    ROW = ("| Spoofed claim | verified_direct | " + MARK + " | 2026-01-16 | 2026-01-16 "
           "| \"x\" | apply |")

    def test_spoofed_rows(self):
        for extra in ("    " + self.ROW, "- " + self.ROW, "> " + self.ROW,
                      "| claim | verification |\n| --- | --- |",
                      "- x\n\n    ```\n    " + self.ROW + "\n    ```"):
            with self.subTest(extra=extra[:12]):
                found = findings(after_claims(extra))
                self.assertIn("claims-table", {f.rule for f in found})
                self.assertTrue(all(MARK not in f.message for f in found))

    def test_table_only_in_indented_code_or_fence_is_missing(self):
        start = BASE.index("| claim |")
        end = BASE.index(CLAIMS_END)
        table = BASE[start:end]
        indented = "\n".join("    " + line for line in table.split("\n"))
        self.assertIn("claims-table", rules(BASE[:start] + indented + BASE[end:]))
        fenced = "```\n" + table + "\n```"
        found = findings(BASE[:start] + fenced + BASE[end:])
        self.assertEqual({f.rule for f in found}, {"claims-table"})
        self.assertTrue(any("section needs a table" in f.message for f in found))


class OperationsSectionTests(unittest.TestCase):
    def test_only_the_json_block(self):
        indented = BASE.replace(OPS + "\n", OPS + "\n    {\"operations\": []}\n\n")
        self.assertEqual(rules(indented), {"operations-block"})
        other = BASE.replace(OPS + "\n", OPS + "\n```text\n{\"operations\": []}\n```\n\n")
        self.assertEqual(rules(other), {"operations-block"})
        prose = BASE.replace(OPS + "\n", OPS + "\nOne append to the project note.\n\n")
        self.assertEqual(findings(prose), [])


class CliTests(unittest.TestCase):
    def test_strict_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "vault")
            shutil.copytree(SAMPLE, root)
            (root / REL).write_text(before_ops("- <style>"), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(bv.main([str(root), "--strict"]), 1)
            self.assertIn("[html-block]", out.getvalue())
            self.assertNotIn("style", out.getvalue())


if __name__ == "__main__":
    unittest.main()
