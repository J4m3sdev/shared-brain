"""Slice 2, chunk A1: hidden operations (one fence recognizer, raw HTML) and live-target
checks only for proposals that still wait to be applied."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

import _util  # noqa: F401
import brain_validate as bv
from brain_validate import validate_intake_file, validate_proposal_file, validate_vault
from test_audit_c1 import INTAKE, INTAKE_NAME, PROPOSAL, PROPOSAL_NAME, SCHEMAS, build
from test_audit_d3 import (
    CONFIG,
    PROJECT,
    TARGET,
    full_vault,
    live,
    op,
    ops,
    proposal_findings,
    rules_of,
)

ROOT = Path(__file__).resolve().parent.parent
OPS = "## Operations"


def check(text):
    return validate_proposal_file(PROPOSAL_NAME, text, SCHEMAS["proposal"], CONFIG)


def wrap_ops(before, after):
    """The fixture with `before` just above '## Operations' and `after` at the end."""
    return live(PROPOSAL).replace(OPS, before + "\n" + OPS).rstrip("\n") + "\n" + after + "\n"


def line_of(text, needle):
    return text.split("\n").index(needle) + 1


class HiddenOperationsTests(unittest.TestCase):
    def test_indented_fence_does_not_hide_a_comment(self):
        for lead in ("", "- item\n\n"):
            text = wrap_ops(lead + "    ```\n<!--", "-->")
            with self.subTest(lead=lead):
                found = check(text)
                # The PR #2 fix round also reports the 4-space fence as ambiguous;
                # slice 3 also reports the closing '-->' on its own.
                self.assertEqual(sorted((f.rule, f.line, f.severity) for f in found),
                                 [("ambiguous-fence", line_of(text, "    ```"), "error"),
                                  ("html-comment", line_of(text, "<!--"), "error"),
                                  ("html-comment", line_of(text, "-->"), "error")])

    def test_html_blocks_are_errors(self):
        for before, after in (("<style>", "</style>"), ("<script>", "</script>"),
                              ("<details>", "</details>"), ("  <div hidden>", "</div>"),
                              ("<?x", "?>"), ("<!X", ">")):
            text = wrap_ops(before, after)
            with self.subTest(before=before):
                found = check(text)
                self.assertEqual(rules_of(found), {"html-block"})
                lines = {line_of(text, x) for x in (before, after) if x.lstrip()[:1] == "<"}
                self.assertEqual({f.line for f in found}, lines)
                self.assertTrue(all(f.severity == "error" and "<" not in f.message
                                    for f in found))

    def test_html_block_inside_list_item(self):
        text = wrap_ops("- item\n\n    <style>", "")
        self.assertEqual(rules_of(check(text)), {"html-block"})

    def test_fenced_code_may_hold_html(self):
        text = wrap_ops("```text\n<!-- fine -->\n<style>\n```\n", "")
        self.assertEqual(check(text), [])

    def test_inline_code_may_hold_a_comment_opener(self):
        self.assertEqual(check(wrap_ops("Prose with `<!--` and ``<!-- x`` in code.\n", "")),
                         [])

    def test_code_span_from_the_line_above_is_not_trusted(self):
        # "a `b" + newline + "`" is one span, so the second line's <!-- is a real comment.
        text = wrap_ops("a `b\n`<!--` c\n", "")
        self.assertEqual([(f.rule, f.line) for f in check(text)],
                         [("html-comment", line_of(text, "`<!--` c"))])

    def test_closing_fence_indented_four_spaces_does_not_close(self):
        text = live(PROPOSAL).replace("]}\n```", "]}\n    ```")
        found = check(text)
        self.assertEqual(rules_of(found), {"operations-block"})

    def test_intake_html_block_is_a_warning(self):
        text = INTAKE + "\n<details>\nhidden\n</details>\n"
        found = validate_intake_file(INTAKE_NAME, text, SCHEMAS["intake"])
        self.assertEqual([(f.rule, f.severity) for f in found],
                         [("html-block", "warning"), ("html-block", "warning")])

    def test_intake_inline_code_comment_opener_is_fine(self):
        text = INTAKE + "\nThe marker `<!--` starts a comment.\n"
        self.assertEqual(validate_intake_file(INTAKE_NAME, text, SCHEMAS["intake"]), [])

    def test_example_proposals_still_pass(self):
        self.assertEqual(validate_vault(ROOT / "examples/vault-sample"), [])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(bv.main([str(ROOT / "examples/vault-sample"), "--strict"]), 0)


def with_status(text, status):
    return text.replace("status: pending", "status: " + status)


class StatusTests(unittest.TestCase):
    def test_applied_proposal_survives_its_target_changing(self):
        edited = live(PROPOSAL, PROJECT)  # hashes point at PROJECT ...
        files = full_vault(with_status(edited, "applied"))
        files[TARGET] = PROJECT + "- applied entry\n"  # ... which the publisher then edited
        self.assertEqual(proposal_findings(files), [])
        files["intake/proposals/" + PROPOSAL_NAME] = edited
        self.assertEqual(rules_of(proposal_findings(files)), {"expected-hash-mismatch"})

    def test_rejected_proposal_may_target_a_missing_file(self):
        proposal = ops(op("append_under_heading", "projects/missing.md"),
                       op("create_file", TARGET))
        self.assertEqual(proposal_findings(full_vault(with_status(proposal, "rejected"))), [])
        self.assertEqual(rules_of(proposal_findings(full_vault(proposal))),
                         {"target-missing", "create-exists"})

    def test_held_proposal_is_still_checked(self):
        files = full_vault(with_status(live(PROPOSAL, PROJECT + "edited\n"), "held"))
        self.assertEqual(rules_of(proposal_findings(files)), {"expected-hash-mismatch"})

    def test_applied_proposal_keeps_other_checks(self):
        proposal = with_status(ops(op("create_file", "intake/x.md"),
                                   op("replace_once", TARGET)), "applied")
        proposal = proposal.replace("source_sha256: a0", "source_sha256: b0")
        found = rules_of(proposal_findings(full_vault(proposal)))
        self.assertEqual(found, {"op-denied", "op-not-writable", "auto-apply-ineligible",
                                 "source-hash-mismatch"})

    def test_status_gate_ignores_examples_folders(self):
        with tempfile.TemporaryDirectory() as root:
            build(root, {"intake/" + INTAKE_NAME: INTAKE, ".brain-examples": "",
                         "intake/proposals/" + PROPOSAL_NAME: live(PROPOSAL, "x")})
            self.assertEqual(validate_vault(root), [])


if __name__ == "__main__":
    unittest.main()
