"""Slice 3 part A: carried-over hardening from the PR #2 re-audit (ids N1 to N15).

Every test asserts a specific rule id or exit behavior. Proposal cases reuse the sample
vault's auto_apply launch-status proposal (see test_container_markdown)."""

import contextlib
import errno
import io
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _util  # noqa: F401
import brain_new_intake as ni
import brain_validate as bv
from test_audit_c1 import INTAKE, INTAKE_NAME, SCHEMAS
from test_container_markdown import BASE, OPS, REL, SAMPLE, after_claims, before_ops, findings
from test_new_intake import NAME, Base, run

ROOT = Path(__file__).resolve().parent.parent
POSIX = os.name != "nt"
MARK = "zqxmarker"
AT = "@"


def rules(text):
    return {f.rule for f in findings(text)}


def hide_operations(opener, closer):
    """BASE with `opener` above '## Operations' and `closer` at the end, so a renderer
    that honors the opener hides the whole operations section."""
    return BASE.replace(OPS, opener + "\n" + OPS).rstrip("\n") + "\n" + closer + "\n"


def intake_rules(body):
    found = bv.validate_intake_file(INTAKE_NAME, INTAKE + body, SCHEMAS["intake"])
    return {f.rule for f in found}


class EmailAutolinkTests(unittest.TestCase):
    """N8: email-autolink masking never hides HTML, and every email autolink is private."""

    def test_html_disguised_as_email_autolink_is_reported(self):
        for opener, rule in (("<!--" + AT + "x>", "html-comment"),
                             ("- <!--" + AT + "x>", "html-comment"),
                             ("<?x" + AT + "y>", "html-block"),
                             ("<!X" + AT + "y>", "html-block"),
                             ("</x" + AT + "y>", "html-block")):
            with self.subTest(opener=opener):
                self.assertIn(rule, rules(hide_operations(opener, "-->")))

    def test_single_label_email_autolink_is_privacy_checked(self):
        email = "alex" + AT + "acme"
        self.assertEqual(rules(before_ops("Mail <" + email + "> today.")),
                         {"privacy-email-address"})
        self.assertEqual(bv.scan_privacy("<" + email + ">"), [(1, "email-address")])
        self.assertEqual(bv.scan_privacy(email), [])  # bare single-label text is not a link
        self.assertEqual(intake_rules("\nMail <" + email + ">.\n"), {"privacy-email-address"})


class InstructionFileTests(unittest.TestCase):
    """N9: host override instruction files are reserved at any depth."""

    def test_override_files_denied_at_any_depth(self):
        config = {"writable_roots": ["projects/"], "deny": []}
        for target in ("AGENTS.override.md", "CLAUDE.local.md", "projects/AGENTS.override.md",
                       "projects/a/b/claude.local.md", "projects/x/Agents.Override.MD"):
            with self.subTest(target=target):
                self.assertIn("op-denied",
                              {rule for rule, _ in bv._op_path_problems(target, config)})

    def test_nested_target_in_a_proposal(self):
        old = '"path": "projects/example-acme-website.md"'
        self.assertIn(old, BASE)
        for name in ("AGENTS.override.md", "CLAUDE.local.md"):
            with self.subTest(name=name):
                text = BASE.replace(old, '"path": "projects/acme/' + name + '"')
                self.assertIn("op-denied", rules(text))


class EscapedBacktickTests(unittest.TestCase):
    """N1: a backslash-escaped backtick never opens a code span."""

    def test_mask_respects_backslashes(self):
        self.assertEqual(bv._mask_inline_code("\\`<b>`"), "\\ <b>`")
        self.assertEqual(bv._mask_inline_code("\\\\`<b>`"), "\\\\     ")  # escaped backslash
        self.assertEqual(bv._mask_inline_code("\\``x` <b>"), "\\     <b>")  # rest of the run

    def test_escaped_backtick_style_is_reported(self):
        text = hide_operations("Note \\`<style>` " + MARK, "\\`</style>`")
        found = findings(text)
        self.assertIn("html-block", {f.rule for f in found})
        self.assertTrue(all(MARK not in f.message for f in found))

    def test_strict_cli_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "vault")
            shutil.copytree(SAMPLE, root)
            (root / REL).write_text(hide_operations("\\`<style>`", "\\`</style>`"), "utf-8")
            code, out = _cli(str(root), "--strict")
        self.assertEqual(code, 1)
        self.assertIn("[html-block]", out)


class ListFenceTests(unittest.TestCase):
    """N2: a 1-3 space fence while a list may be open is ambiguous, not a fence."""

    def test_list_continuation_fence_cannot_hide_a_comment(self):
        for lead in ("- note\n  ~~~", "1. note\n   ```", "- note\nlazy text\n  ~~~",
                     "- note\n\n  ~~~"):
            with self.subTest(lead=lead):
                found = rules(hide_operations(lead + "\n<!--", "-->"))
                self.assertIn("ambiguous-fence", found)
                self.assertIn("html-comment", found)

    def test_list_continuation_fence_cannot_spoof_claims(self):
        row = "| Spoofed | reported_claim | x | 2026-01-16 | 2026-01-16 | \"x\" | apply |"
        text = after_claims("- note\n  ~~~\n" + row)
        found = rules(text)
        self.assertIn("ambiguous-fence", found)
        self.assertIn("claims-table", found)

    def test_stray_comment_end_is_reported(self):
        self.assertEqual(rules(before_ops("Some text --> " + MARK)), {"html-comment"})
        self.assertEqual(findings(before_ops("Arrow in code: `-->`.")), [])

    def test_fence_after_a_closed_list_is_still_a_fence(self):
        self.assertEqual(findings(before_ops("- a\n\nPara.\n\n  ```text\n<style>\n  ```")), [])

    def test_fence_ranges_skip_list_fences(self):
        self.assertEqual(bv._fence_ranges(["- a", "  ~~~", "x", "~~~"]), [(3, None)])
        self.assertEqual(bv._fence_ranges(["- a", "", "b", "", " ~~~", "~~~"]), [(4, 5)])


class UnicodeWhitespaceTests(unittest.TestCase):
    """N6: only ASCII spaces and tabs are indentation or blank."""

    def test_nbsp_indent_is_not_code(self):
        nbsp = "\u00a0" * 4
        for snippet in ("Para.\n\n" + nbsp + "<style>", "Para.\n" + nbsp + "\n    <style>",
                        "\u3000" * 4 + "<!-- x"):
            with self.subTest(snippet=snippet[:8]):
                self.assertTrue(rules(before_ops(snippet)) & {"html-block", "html-comment"})

    def test_code_lines_ascii_only(self):
        self.assertEqual(bv._code_lines(["", "    x", "", "\u00a0" * 4 + "y"]),
                         [False, True, True, False])


class ObsidianCommentTests(unittest.TestCase):
    """N6: Obsidian %% comments cannot hide sections."""

    def test_comment_hiding_operations_is_reported(self):
        found = findings(hide_operations("%%", "%%"))
        self.assertIn("obsidian-comment", {f.rule for f in found})
        self.assertTrue(all(f.severity == "error" for f in found))

    def test_inline_and_intake(self):
        self.assertEqual(rules(before_ops("Text %%hidden%% text.")), {"obsidian-comment"})
        self.assertEqual(findings(before_ops("Use `%%` in code.")), [])
        found = bv.validate_intake_file(INTAKE_NAME, INTAKE + "\n%%\n## Hidden\n%%\n",
                                        SCHEMAS["intake"])
        self.assertEqual({(f.rule, f.severity) for f in found}, {("obsidian-comment", "warning")})


class ClaimsBoundaryTests(unittest.TestCase):
    """N7: the claims table ends cleanly, and auto_apply checks every rendered row."""

    def test_line_right_after_table_is_reported(self):
        table_end = BASE.index("\n\n## Operations")
        for extra in ("reported_claim", "Spoofed claim text"):
            with self.subTest(extra=extra):
                text = BASE[:table_end] + "\n" + extra + BASE[table_end:]
                found = findings(text)
                self.assertIn("claims-table", {f.rule for f in found})
                self.assertIn(text.split("\n").index(extra) + 1,
                              {f.line for f in found if f.rule == "claims-table"})

    def test_auto_apply_checks_malformed_rows(self):
        row = next(line for line in BASE.split("\n") if "| verified_direct |" in line)
        for bad in (row.replace("| verified_direct |", "| unknown |"),
                    row.rsplit("|", 2)[0] + "|"):
            with self.subTest(bad=bad[-12:]):
                found = rules(BASE.replace(row, row + "\n" + bad))
                self.assertIn("auto-apply-ineligible", found)
                self.assertIn("claims-table", found)

    def test_blank_line_or_heading_ends_the_table(self):
        self.assertEqual(findings(BASE), [])
        table_end = BASE.index("\n\n## Operations")
        self.assertEqual(findings(BASE[:table_end] + "\n### Notes" + BASE[table_end:]), [])


class FenceShapeTests(unittest.TestCase):
    """N11 and N12."""

    def test_multi_word_tilde_fence_is_banned_in_intake(self):
        self.assertIn("no-code-blocks", intake_rules("\n~~~ a b ~~~\n<style>\n~~~\n"))
        self.assertTrue(bv._FENCE_LIKE_RE.match("~~~ section break ~~~"))

    def test_list_nested_indented_code_in_operations(self):
        text = BASE.replace(OPS + "\n", OPS + "\n- note\n\n      {\"operations\": []}\n\n")
        self.assertEqual(rules(text), {"operations-block"})


class JsonDepthTests(unittest.TestCase):
    """Item 6: an explicit depth limit, independent of the json module's recursion."""

    def test_depth_limit_is_checked_before_parsing(self):
        deep = "[" * (bv.MAX_JSON_DEPTH + 1) + "]" * (bv.MAX_JSON_DEPTH + 1)
        with mock.patch.object(bv.json, "loads", side_effect=AssertionError("parsed")):
            with self.assertRaises(bv.StrictJSONError):
                bv._strict_json_loads(deep)
        self.assertEqual(bv._strict_json_loads("[" * bv.MAX_JSON_DEPTH
                                               + "]" * bv.MAX_JSON_DEPTH)[0:0], [])
        self.assertEqual(bv._strict_json_loads('{"a": "' + "[" * 500 + '\\""}'),
                         {"a": "[" * 500 + '"'})

    def test_operations_json_rule_without_recursion_error(self):
        start = BASE.index('{"operations"')
        end = BASE.index("```", start)
        nested = '{"operations": ' + "[\n" * 100 + "]\n" * 100 + "}\n"
        found = rules(BASE[:start] + nested + BASE[end:])
        self.assertIn("operations-json", found)
        self.assertNotIn("operations-schema", found)


@unittest.skipUnless(POSIX and bv.DIR_FD_WALK, "needs O_NOFOLLOW and dir_fd")
class PinnedRootTests(unittest.TestCase):
    """N3: the validator opens the root once with O_NOFOLLOW and never reopens it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = os.path.realpath(tmp.name)
        self.root = os.path.join(self.base, "vault")
        shutil.copytree(ROOT / "vault-template", self.root)

    def test_root_opened_once_without_following(self):
        opened, listed = [], []
        real_open, real_scandir = os.open, os.scandir

        def spy_open(path, flags, *args, **kwargs):
            if kwargs.get("dir_fd") is None or path == "vault":
                opened.append((os.fspath(path), flags))
            return real_open(path, flags, *args, **kwargs)

        def spy_scandir(path="."):
            listed.append(path)
            return real_scandir(path)

        with mock.patch.object(os, "open", spy_open), \
                mock.patch.object(os, "scandir", spy_scandir):
            self.assertEqual(bv.validate_vault(self.root), [])
        # The parent by name, then the root once, relative to it, with O_NOFOLLOW.
        self.assertEqual([path for path, _ in opened], [self.base, "vault"], opened)
        self.assertTrue(opened[1][1] & os.O_NOFOLLOW and opened[1][1] & os.O_DIRECTORY)
        self.assertTrue(listed and all(isinstance(p, int) for p in listed), listed)

    def test_root_swapped_for_symlink_midway_is_not_followed(self):
        outside = os.path.join(self.base, "outside")
        shutil.copytree(ROOT / "vault-template", outside)
        secret = "mail " + "alex" + AT + "example" + ".test\n"
        Path(outside, "intake", INTAKE_NAME).write_text(INTAKE + secret, encoding="utf-8")
        real_walk = bv._walk_vault

        def swap_then_walk(handle):
            os.rename(self.root, self.root + "-moved")
            os.symlink(outside, self.root)
            return real_walk(handle)

        with mock.patch.object(bv, "_walk_vault", swap_then_walk):
            found = bv.validate_vault(self.root)
        self.assertEqual(found, [])  # the pinned (moved) template, not the outside folder

    def test_helpers_refuse_a_symlinked_root_path(self):
        link = os.path.join(self.base, "vlink")
        os.symlink(self.root, link)
        with self.assertRaises(OSError):
            bv.open_dir_nofollow(link, [])
        self.assertEqual(bv._vault_path_state(link, "intake"), "error")
        self.assertFalse(bv.is_examples_root(link))


class ExamplesAndPolicyTests(unittest.TestCase):
    """N10: exact 'intake' for examples mode; policy resolved whenever a root is given."""

    def test_intake_case_variant_is_a_real_vault(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "vault")
            shutil.copytree(SAMPLE, root)
            self.assertTrue(bv.is_examples_root(root))
            os.rename(root / "intake", root / "INTAKE")
            self.assertFalse(bv.is_examples_root(root))
            self.assertIn("config-missing", {f.rule for f in bv.validate_vault(root)})

    def test_direct_api_resolves_policy(self):
        text = (SAMPLE / REL).read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "vault")
            shutil.copytree(SAMPLE, root)
            examples = bv.validate_proposal_file(REL, text, SCHEMAS["proposal"], None, root)
            self.assertEqual(examples, [])
            (root / bv.EXAMPLES_MARKER).unlink()
            found = {f.rule for f in bv.validate_proposal_file(REL, text, SCHEMAS["proposal"],
                                                               None, root)}
            self.assertIn("config-missing", found)
            self.assertIn("op-not-writable", found)


class CuratorTests(unittest.TestCase):
    """N14 (N15 is in test_skill_curator's vocabulary test)."""

    def test_curator_missing_config_is_satisfiable(self):
        text = " ".join((ROOT / "curator" / "CURATOR.md").read_text("utf-8").split())
        self.assertNotIn("missing or unreadable, use `review_hold`", text)
        self.assertIn("report that finding to the human first", text)


def _cli(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = bv.main(list(argv))
    return code, out.getvalue()


@unittest.skipUnless(POSIX and bv.DIR_FD_WALK, "needs O_NOFOLLOW and dir_fd")
class WriterPublishTests(Base):
    """N4 and N13: held staging identity, no unsafe fallback, sync errors reported."""

    def leftovers(self):
        return [n for n in self.listing() if n == NAME or n.startswith(ni.TMP_PREFIX)]

    def test_swapped_staging_file_is_not_published_or_removed(self):
        real_stage = ni._stage

        def stage_then_swap(intake, tmp, data):
            fd, ident = real_stage(intake, tmp, data)
            path = os.path.join(self.intake, tmp)
            os.unlink(path)
            Path(path).write_text("not ours\n", encoding="utf-8")
            return fd, ident

        with mock.patch.object(ni, "_stage", stage_then_swap):
            code, out, err = run(*self.args())
        self.assertEqual(code, 1)
        self.assertIn("[file-error]", out)
        self.assertIn("nothing written", err)
        left = self.leftovers()
        self.assertNotIn(NAME, left)
        self.assertEqual(len(left), 1)  # the foreign file is left alone
        self.assertEqual(Path(self.intake, left[0]).read_text("utf-8"), "not ours\n")

    def test_no_link_refuses_and_never_creates_the_final_name(self):
        created = []
        real_open = os.open

        def spy_open(path, flags, *args, **kwargs):
            if flags & os.O_CREAT:
                created.append(os.fspath(path))
            return real_open(path, flags, *args, **kwargs)

        with mock.patch.object(os, "link", side_effect=OSError(errno.EXDEV, "x")), \
                mock.patch.object(os, "open", spy_open):
            code, out, _ = run(*self.args())
        self.assertEqual(code, 1)
        self.assertIn("[publish-unsupported]", out)
        self.assertTrue(created and all(n.startswith(ni.TMP_PREFIX) for n in created))
        self.assertEqual(self.leftovers(), [])

    def test_dir_sync_eio_is_reported(self):
        real_fsync = os.fsync

        def fsync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(errno.EIO, "simulated")
            return real_fsync(fd)

        with mock.patch.object(os, "fsync", fsync):
            code, out, err = run(*self.args())
        self.assertEqual(code, 1)
        self.assertIn("[sync-failed]", out)
        self.assertIn("published", err)
        self.assertEqual(self.leftovers(), [NAME])
        self.assertEqual(run(*self.args())[0], 0)  # the retry confirms it

    def test_identical_retry_needs_no_staging(self):
        self.assertEqual(run(*self.args())[0], 0)
        with mock.patch.object(ni, "_stage", side_effect=OSError(errno.ENOSPC, "full")):
            code, out, _ = run(*self.args())
        self.assertEqual(code, 0)
        self.assertIn("identical", out)


@unittest.skipUnless(POSIX and ni.fcntl is not None and bv.DIR_FD_WALK, "needs fcntl.flock")
class WriterLockTests(Base):
    """N5: lock errors and bad timeouts fail closed."""

    def test_lock_error_refuses(self):
        for err in (errno.ENOLCK, errno.EBADF):
            with self.subTest(err=errno.errorcode[err]), \
                    mock.patch.object(ni.fcntl, "flock", side_effect=OSError(err, MARK)):
                code, out, err_text = run(*self.args())
                self.assertEqual(code, 1)
                self.assertIn("[lock-failed]", out)
                self.assertIn(errno.errorcode[err], out)
                self.assertNotIn("Traceback", out + err_text)
                self.assertNotIn(MARK, out + err_text)
                self.assertNotIn(self.vault, out + err_text)
                self.assertNotIn(NAME, self.listing())
                self.assertFalse([n for n in self.listing() if n.startswith(ni.TMP_PREFIX)])

    def test_bad_lock_timeouts_are_usage_errors(self):
        for value in ("nan", "inf", "-Infinity", "-1", "1e999", "soon"):
            with self.subTest(value=value), \
                    mock.patch.dict(os.environ, {ni.LOCK_TIMEOUT_ENV: value}):
                code, out, err = run(*self.args())
                self.assertEqual(code, 2)
                self.assertIn(ni.LOCK_TIMEOUT_ENV, err)
                self.assertNotIn(NAME, self.listing())
        with mock.patch.dict(os.environ, {ni.LOCK_TIMEOUT_ENV: "0"}):
            self.assertEqual(run(*self.args())[0], 0)


if __name__ == "__main__":
    unittest.main()
