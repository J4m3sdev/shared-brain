"""Issue #5 (post-v1 edge-case hardening), the validator items: symlinked command-line
paths are named vault-relative, link and code-span masking follows CommonMark at its
edges (DEL, invalid destinations, nested links), and only a plain level 2 heading opens
the Claims section. Fake data only; private-looking values are built at runtime."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _util  # noqa: F401
import brain_publish as bp
import brain_validate as bv
from test_slice4_part_a import proposal_rules, valid_proposal

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "vault-template"
EID = "0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f"
NOTE = "intake/2026-01-15-" + EID + "-coder.md"
PROPOSAL = "intake/proposals/2026-01-15-acme-website-status.md"
EMAIL = "alex" + "@" + "example.test"
KEY = "s" + "k-" + "a" * 22  # the api-key pattern
DEL = "\x7f"
B = "`"
POSIX_LINKS = hasattr(os, "symlink") and os.name == "posix"


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = bv.main(argv)
    return code, out.getvalue(), err.getvalue()


@contextlib.contextmanager
def working_dir(path):
    """cd into path with $PWD set, as a shell would."""
    before = os.getcwd()
    os.chdir(path)
    try:
        with mock.patch.dict(os.environ, {"PWD": path}):
            yield
    finally:
        os.chdir(before)


# --------------------------------------------------------------------------
# Item 1: a symlinked path argument is never shown by an absolute path
# --------------------------------------------------------------------------

@unittest.skipUnless(POSIX_LINKS, "needs POSIX symlinks")
class SymlinkArgumentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        t = self.tmp
        vault = os.path.join(t, "vault")
        shutil.copytree(TEMPLATE, vault)
        os.makedirs(os.path.join(t, "outside", "intake"))
        for name in ("n.md", "p.md", "intake/" + NOTE.split("/")[1]):
            Path(t, "outside", name).write_text("not a note\n", encoding="utf-8")
        os.symlink(os.path.join(t, "outside", "n.md"), os.path.join(vault, NOTE))
        os.symlink(os.path.join(t, "outside", "p.md"), os.path.join(vault, PROPOSAL))
        os.symlink(os.path.join(t, "outside"), os.path.join(vault, "projects", "linkdir"))
        os.symlink(vault, os.path.join(t, "vlink"))
        vault2 = os.path.join(t, "vault2")
        os.makedirs(vault2)
        os.symlink(os.path.join(t, "outside", "intake"), os.path.join(vault2, "intake"))
        os.symlink(os.path.join(t, "outside", "n.md"), os.path.join(t, "file-link.md"))
        os.symlink(os.path.join(t, "nowhere"), os.path.join(t, "broken"))

    # argument (relative to the temporary folder) -> the one symlink finding's path
    CASES = {
        "vault/" + NOTE: NOTE,  # a symlinked note, to a file outside the vault
        "vault/" + PROPOSAL: PROPOSAL,
        "vault2/" + NOTE: "intake",  # a symlinked folder between root and note
        "vlink": ".",  # a symlinked vault root
        "vlink/": ".",
        "vlink/intake/..": ".",
        "vlink/" + NOTE: ".",
        "vault/projects/linkdir": ".",  # a symlinked folder passed as the vault
        "vault/projects/linkdir/..": "linkdir",
        "file-link.md": "file-link.md",  # a link outside any vault
        "broken": "broken",
    }

    def check(self, arg, expected):
        for fmt in ([], ["--format", "json"]):
            with self.subTest(arg=arg, fmt=fmt):
                code, out, err = run([arg, *fmt])
                self.assertEqual(code, 1, out + err)
                for folder in {self.tmp, os.path.realpath(self.tmp)}:
                    self.assertNotIn(folder, out + err)
                if fmt:
                    found = [(f["path"], f["rule"]) for f in json.loads(out)["findings"]]
                    self.assertEqual(found, [(expected, "symlink")])
                else:
                    self.assertEqual(len(out.splitlines()), 1, out)
                    self.assertTrue(out.startswith(expected + ":1: [symlink] "), out)

    def test_absolute_symlinked_arguments_show_vault_relative_paths(self):
        for arg, expected in self.CASES.items():
            self.check(os.path.join(self.tmp, arg), expected)

    def test_relative_symlinked_arguments_show_vault_relative_paths(self):
        with working_dir(self.tmp):
            for arg, expected in self.CASES.items():
                self.check(arg, expected)
        with working_dir(os.path.join(self.tmp, "vlink", "intake")):  # cd'd into the link
            self.check(NOTE.split("/")[1], ".")
            self.check("..", ".")

    def test_vault_walk_names_every_link_vault_relative(self):
        code, out, _ = run([os.path.join(self.tmp, "vault"), "--format", "json"])
        found = {(f["path"], f["rule"]) for f in json.loads(out)["findings"]}
        self.assertEqual(found, {(NOTE, "symlink"), (PROPOSAL, "symlink"),
                                 ("projects/linkdir", "symlink")})
        self.assertNotIn(self.tmp, out)

    def test_vault_root_symlink_is_relative_to_the_argument(self):
        self.assertEqual(bv.vault_root_symlink(os.path.join(self.tmp, "vlink")), ".")
        self.assertEqual(bv.vault_root_symlink(
            os.path.join(self.tmp, "vault", "projects", "linkdir", "..")), "linkdir")
        self.assertIsNone(bv.vault_root_symlink(os.path.join(self.tmp, "vault")))


# --------------------------------------------------------------------------
# Item 2: link and code-span masking at the edges of CommonMark
# --------------------------------------------------------------------------

def html_rules(line):
    return {f.rule for f in bv._html_findings("x.md", line, 1, "error")}


def with_body(extra):
    """The valid proposal with extra lines in a section of their own."""
    return valid_proposal().replace("## Operations", "## Notes\n\n" + extra + "\n\n## Operations")


class MaskingEdgeTests(unittest.TestCase):
    # CommonMark reads none of these tails as a link or autolink (a DEL or a space in a
    # destination, more than 32 nested parentheses), so the first backtick opens a span
    # with the second and <b> is rendered as HTML. Each was masked as code before.
    HIDDEN = {
        "DEL in a destination": "[x](a" + DEL + B + ") " + B + " <b> " + B,
        "DEL after an escape": "[x](a\\" + DEL + B + ") " + B + " <b> " + B,
        "escaped space": "[x](a\\ " + B + ") " + B + " <b> " + B,
        "33 parentheses": "[x](" + "(" * 33 + "a" + B + ")" * 33 + ") " + B + " <b> " + B,
        "DEL in an autolink": "<http://a" + DEL + B + "> " + B + " <b> " + B,
    }
    # The same shapes CommonMark does read as a link or autolink: <b> is code.
    MASKED = {
        "destination": "[x](a" + B + ") " + B + " <b> " + B,
        "escaped paren": "[x](a\\)" + B + ") " + B + " <b> " + B,
        "32 parentheses": "[x](" + "(" * 32 + "a" + B + ")" * 32 + ") " + B + " <b> " + B,
        "autolink": "<http://a" + B + "> " + B + " <b> " + B,
        "pointy destination with DEL": "[x](<./a" + DEL + ">) " + B + "<b>" + B,
    }

    def test_html_after_an_invalid_link_tail_is_never_hidden(self):
        for name, line in self.HIDDEN.items():
            with self.subTest(name=name):
                self.assertIn("html-block", html_rules(line))
                self.assertFalse(bp.append_text_safe(line))
                self.assertIn("html-block", proposal_rules(with_body(line)))

    def test_valid_link_tails_still_mask_code(self):
        for name, line in self.MASKED.items():
            with self.subTest(name=name):
                self.assertEqual(html_rules(line), set())
                self.assertEqual(proposal_rules(with_body(line)), set())

    def test_del_in_link_text_or_code_spans_does_not_shift_masking(self):
        cases = {
            "[a" + DEL + "b](x) " + B + "<b>" + B: set(),
            "[a" + DEL + "b](x) <b>": {"html-block"},
            B + "a" + DEL + "<b>" + B: set(),
            B + DEL + B + " <b> " + B + DEL + B: {"html-block"},
            B + DEL + B + " %% " + B + DEL + B: {"obsidian-comment"},
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                masked, _ = bv._mask_markup_line(line)
                self.assertEqual(len(masked), len(line))
                self.assertEqual(html_rules(line), expected)

    def test_nested_and_invalid_links_fail_closed(self):
        # Reference links have no tail on the line: backticks in them pair as usual.
        self.assertEqual(html_rules("[a [b][ref]][ref] " + B + "<b>" + B), set())
        self.assertEqual(html_rules("[a " + B + "<b>" + B + "][ref]"), set())
        # Seen as text by a reader, so reported.
        for line in ("[a [b][ref]][ref] <b>", "[a [b](x)](y) <b>", "[x](<bad dest) <b>",
                     "[x](a b) <b>", "[x](a(b <b>", "[x](a(b) <b>"):
            with self.subTest(line=line):
                self.assertEqual(html_rules(line), {"html-block"})
        # A link that is invalid (or may go on in the next line) leaves the rest of the
        # line unmasked: reported even where a renderer shows <b> as code.
        for line in ("[a [b](x)](y) " + B + "<b>" + B, "[x](<bad dest) " + B + "<b>" + B,
                     "[x](a b) " + B + "<b>" + B, "[x](a(b " + B + "<b>" + B):
            with self.subTest(line=line):
                self.assertEqual(html_rules(line), {"html-block"})

    def test_privacy_hits_in_every_construct_are_found(self):
        for value, rule in ((EMAIL, "privacy-email-address"), (KEY, "privacy-api-key")):
            places = (
                "[" + value + DEL + "](x)",  # link text with DEL
                "[x](" + value + DEL + ")",  # invalid destination
                "[x](https://example.test/" + value + ")",  # valid destination
                B + DEL + value + DEL + B,  # code span with DEL
                "[a [" + value + "][ref]][ref]",  # nested reference link
                "[" + value + "](<bad dest)",
                "[x](a " + value + ")",
                "<https://example.test/" + value + ">",  # autolink
                "## [" + value + "](guide)",  # linked heading
            )
            for line in places:
                with self.subTest(line=line):
                    self.assertIn(rule, proposal_rules(with_body(line)))


# --------------------------------------------------------------------------
# Item 3: only a plain level 2 heading opens the Claims section
# --------------------------------------------------------------------------

class ClaimsHeadingTests(unittest.TestCase):
    HEADING = "## Claims & Provenance"

    def test_plain_level_2_heading_is_the_claims_section(self):
        valid = valid_proposal()
        self.assertEqual(proposal_rules(valid), set())
        self.assertEqual(bp.claim_levels(valid), ["verified_direct"])
        for same in ("## Claims &amp; Provenance", "  ## Claims & Provenance ##"):
            with self.subTest(heading=same):
                text = valid.replace(self.HEADING, same)
                self.assertEqual(proposal_rules(text), set())
                self.assertEqual(bp.claim_levels(text), ["verified_direct"])

    def test_linked_or_wrong_level_heading_has_no_claims(self):
        cases = {
            "## [Claims & Provenance](guide)": {"missing-section", "ambiguous-heading"},
            "## [Claims & Provenance][ref]": {"missing-section"},
            "## <Claims & Provenance>": {"missing-section"},
            "# Claims & Provenance": {"missing-section"},
            "### Claims & Provenance": {"missing-section"},
            "###### Claims & Provenance": {"missing-section"},
        }
        for heading, expected in cases.items():
            with self.subTest(heading=heading):
                text = valid_proposal().replace(self.HEADING, heading)
                rules = proposal_rules(text)
                self.assertTrue(expected <= rules, rules)
                _, body, line = bv.parse_frontmatter(text)
                self.assertNotIn("Claims & Provenance", bv._sections(body.split("\n"), line)[0])
                self.assertEqual(bp.claim_levels(text), [])  # the publisher agrees


if __name__ == "__main__":
    unittest.main()
