"""The consolidated fix round for the two pre-public audits (Codex items 1 to 16, Gemini
items folded in). One named regression test (or more) per item; each fails on the code
before the fix round. Fake data only; private-looking values are built at runtime."""

import errno
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _util  # noqa: F401
import brain_new_intake as bni
import brain_publish as bp
import brain_validate as bv
import test_slice4_part_a as part_a
from test_publish import APPEND, EID, EID2, PROJECT, ROOT
from test_slice3_fix_round import CREATE, POSIX, quiet
from test_slice4_part_a import CLAIMS_TABLE, EMAIL, S4Vault, proposal_rules, valid_proposal

NESTED = dict(CREATE, path="projects/launch/acme-launch.md")


def _saved(data):
    """The (path, rule) findings of a run, and the paths of rollback-saved files."""
    found = [(f["path"], f["rule"]) for f in data["findings"]]
    return found, [path for path, rule in found if rule == "rollback-saved"]


# --------------------------------------------------------------------------
# Codex 1: publisher recovery never overwrites what it did not stage
# --------------------------------------------------------------------------

class PublisherRecoveryTests(S4Vault):
    def test_codex1_edit_right_after_the_rename_is_kept(self):
        rel = self.proposal("acme-one", [APPEND])
        original = self.read(PROJECT)
        real = os.rename
        calls = []

        def rename_then_edit(src, dst, **kw):
            real(src, dst, **kw)
            if not calls:  # Sam saves the note the moment after the publisher's rename
                calls.append(dst)
                d = kw["dst_dir_fd"]
                fd = os.open(".sam", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644, dir_fd=d)
                os.write(fd, b"Sam's edit\n")
                os.close(fd)
                real(".sam", dst, src_dir_fd=d, dst_dir_fd=d)

        with mock.patch.object(bp.os, "rename", rename_then_edit):
            code, data = self.run_json()
        self.assertEqual(code, 2)
        self.assertEqual(self.read(PROJECT), b"Sam's edit\n")
        found, saved = _saved(data)
        self.assertIn((PROJECT, "rollback-conflict"), found)
        self.assertEqual([self.read(path) for path in saved], [original])
        self.assertTrue(saved[0].startswith("_meta/rollback-"))
        self.assertEqual(self.status_of(rel), "status: pending")

    def test_codex1_swapped_rename_and_failed_restore_never_lose_the_original(self):
        self.proposal("acme-one", [APPEND])
        original = self.read(PROJECT)
        real = os.rename
        calls = []

        def swap_then_rename(src, dst, **kw):
            if not calls:
                part_a._swap_tmp(kw["src_dir_fd"], src)
            calls.append(dst)
            return real(src, dst, **kw)

        with mock.patch.object(bp.os, "rename", swap_then_rename), \
                mock.patch.object(bp, "_restore_over", return_value=False):
            code, data = self.run_json()
        self.assertEqual(code, 2)
        self.assertEqual(self.read(PROJECT), b"foreign\n")
        _, saved = _saved(data)
        self.assertEqual([self.read(path) for path in saved], [original])
        self.assertEqual([f for f in bv.validate_vault(self.vault) if f.path == saved[0]], [])


# --------------------------------------------------------------------------
# Codex 5 / Gemini 3: one name check for every emitted value
# --------------------------------------------------------------------------

MAC = "-".join(["00", "1a", "2b", "3c", "4d", "5e"])
KEY = "s" + "k-" + "a" * 22


class NamePrivacyTests(S4Vault):
    def test_codex5_mac_after_a_separator_is_private(self):
        colon = MAC.replace("-", ":")
        for value in ("intake/proposals/2026-01-16-" + MAC + ".md",
                      "intake/2026-01-15-" + EID + "-" + MAC + ".md",
                      "projects/host-" + colon + ".md", "acme-" + MAC + "-notes"):
            with self.subTest(value=value):
                self.assertTrue(bv.private_name(value))
        for value in ("intake/2026-01-15-" + EID + "-coder.md", PROJECT,
                      "intake/proposals/2026-01-16-acme-ab-launch.md"):
            with self.subTest(value=value):
                self.assertFalse(bv.private_name(value))

    def test_codex5_mac_in_a_proposal_name_reaches_no_sink(self):
        self.proposal("acme-" + MAC, [APPEND])
        code, out, ledger, receipts = self.everything()
        self.assertEqual(code, 0)
        for sink in (out, ledger, receipts):
            self.assertNotIn(MAC, sink)

    def test_codex5_index_links_are_checked_as_rendered(self):
        name = "acme" + "." + "internal"  # a private host name once .md is dropped
        self.proposal("acme-launch", [dict(CREATE, path=f"projects/{name}.md")])
        code, data = self.run_json()
        self.assertEqual(code, 1)
        self.assertEqual(data["results"][0]["findings"],
                         [{"rule": "index-private", "op": None}])
        self.assertNotIn(name, self.read("_index/projects.md").decode("utf-8"))

    def test_codex5_agent_slug_goes_through_the_name_check(self):
        args = ["--vault", self.vault, "--agent", "coder-" + KEY, "--scope", "projects/acme",
                "--source", "Launch checklist", "--date", "2026-01-15", "--format", "json"]
        code, out, err = quiet(bni.main, args)
        self.assertEqual(code, 1)
        self.assertIn("privacy-api-key", out)
        self.assertNotIn(KEY, out + err)

    def test_codex5_validator_output_never_echoes_a_private_file_name(self):
        rel = "intake/proposals/2026-01-16-" + KEY + ".md"
        self.write(rel, "not a proposal\n")
        for fmt in ("json", "text"):
            with self.subTest(fmt=fmt):
                code, out, err = quiet(bv.main, [self.vault, "--format", fmt])
                self.assertEqual(code, 1)
                self.assertNotIn(KEY, out + err)
                self.assertIn("intake/proposals/" + bv.REDACTED, out)


# --------------------------------------------------------------------------
# Codex 6: applied records are bound to their proposal files
# --------------------------------------------------------------------------

class AppliedBindingTests(S4Vault):
    def test_codex6_record_with_another_event_is_ledger_invalid(self):
        self.proposal("acme-first", [APPEND])
        self.assertEqual(self.publish()[0], 0)
        ledger = Path(self.path(bp.LEDGER))
        record = json.loads(ledger.read_text("utf-8"))
        record["events"][0]["event_id"] = EID2  # the intake path and hash are left alone
        ledger.write_text(json.dumps(record) + "\n", encoding="utf-8")
        rel = self.proposal("acme-second", [dict(APPEND, text="- 2026-01-17: Second.")],
                            events=(EID2,))
        code, data = self.run_json()
        self.assertEqual(code, 2)
        self.assertEqual([f["rule"] for f in data["findings"]], ["ledger-invalid"])
        self.assertEqual(self.status_of(rel), "status: pending")

    def test_codex6_bare_applied_status_is_reported(self):
        rel = "intake/proposals/2026-01-16-acme-typed.md"
        self.write(rel, "---\nstatus: applied\n---\n")
        before = self.read(rel)
        code, data = self.run_json()
        self.assertEqual(code, 1)
        result = data["results"][0]
        self.assertEqual((result["path"], result["status"]), (rel, "invalid"))
        self.assertNotEqual(result["findings"], [])
        self.assertEqual(self.read(rel), before)
        self.assertFalse(os.path.exists(self.path(bp.LEDGER)))

    def test_codex6_applied_file_the_publisher_would_refuse_blocks_nothing(self):
        typed = self.proposal("acme-typed", [dict(APPEND, text="- 2026-01-16: Done.\n## Other")],
                              status="applied")
        real = self.proposal("acme-real", [APPEND])
        code, results, _ = self.results()
        self.assertEqual(results[real]["status"], "applied")
        self.assertEqual(results[typed]["status"], "invalid")
        self.assertIn({"rule": "append-text", "op": 0}, results[typed]["findings"])
        self.assertEqual(code, 1)


# --------------------------------------------------------------------------
# Codex 7 / Gemini 1: code spans and links read left to right, failing closed
# --------------------------------------------------------------------------

B = "`"


class LeftToRightMarkupTests(S4Vault):
    HIDDEN = {
        "code span first": "- " + B + "[a](b" + B + ") <!-- " + B,
        "code span first, html": "- " + B + "[a](b" + B + ") <div hidden> " + B,
        "code span first, %%": B + "[a](b" + B + ") %% " + B,
        "no opener": "- foo](bar" + B + ") " + B + "x <div hidden> " + B,
        "escaped opener": "- \\[a](b" + B + ") " + B + "x <!-- " + B,
        "balanced parens in a span": B + "[Acme](a(b)" + B + "c) <!-- " + B,
        "title on the next line": "- [x](b\n  \"a" + B + "b\") <!-- " + B,
        "link text from the line before": "- [x\n  y](b" + B + ") <!-- " + B,
    }

    def test_codex7_markup_after_a_backtick_in_a_link_is_never_hidden(self):
        for name, text in self.HIDDEN.items():
            with self.subTest(name=name):
                self.assertFalse(bp.append_text_safe(text))
                self.assertNotEqual(bv._html_findings("x", text, 1, "error"), [])

    def test_codex7_plain_links_and_code_still_pass(self):
        for text in ("- see [docs](https://example.test/a" + B + "b) and " + B + "<div>" + B,
                     "- use " + B + "<div>" + B + " in code", "- [x](a) and " + B + "%%" + B):
            with self.subTest(text=text):
                self.assertTrue(bp.append_text_safe(text))

    def test_codex7_publisher_refuses_the_append(self):
        rel = self.proposal("acme-one", [dict(APPEND, text=self.HIDDEN["balanced parens in"
                                                                       " a span"])])
        original = self.read(PROJECT)
        code, data = self.run_json()
        self.assertEqual((code, data["results"][0]["status"]), (1, "invalid"))
        self.assertEqual(self.read(PROJECT), original)
        self.assertEqual(self.status_of(rel), "status: rejected")


# --------------------------------------------------------------------------
# Codex 8: equivalent Claims sections; Codex 9: status lines and nested headings
# --------------------------------------------------------------------------

class HeadingAndStatusTests(S4Vault):
    def test_codex8_linked_claims_heading_is_a_duplicate(self):
        self.assertEqual(proposal_rules(valid_proposal()), set())
        for heading in ("## [Claims & Provenance](guide)", "## [Claims & Provenance][ref]",
                        "## <Claims & Provenance>"):
            with self.subTest(heading=heading):
                text = valid_proposal() + "\n" + heading + "\n" + CLAIMS_TABLE
                self.assertIn("duplicate-section", proposal_rules(text))

    def test_codex8_headings_in_shallow_list_continuations_are_refused(self):
        cases = {
            "setext": ("\n- item\n\n  Claims & Provenance\n    ---\n" + CLAIMS_TABLE,
                       "setext-heading"),
            "atx": ("\n- item\n\n  ## Operations\n", "ambiguous-heading"),
        }
        for name, (tail, rule) in cases.items():
            with self.subTest(name=name):
                self.assertIn(rule, proposal_rules(valid_proposal() + tail))

    def test_codex9_any_list_marker_before_a_status_line_holds(self):
        for text in ("- done\r\n1. status: done", "1) status: done", "> 1. **status**: x",
                     "- > - status: x"):
            with self.subTest(text=text):
                rel = self.proposal("acme-one", [dict(APPEND, text=text)])
                _, results, _ = self.results()
                self.assertNotEqual(results[rel]["status"], "applied")
                os.remove(self.path(rel))

    def test_codex9_nested_headings_of_any_level_are_refused(self):
        for level in range(1, 7):
            text = "- done\n> " + "#" * level + " Other"
            with self.subTest(level=level):
                self.assertFalse(bp.append_text_safe(text))


# --------------------------------------------------------------------------
# Codex 14: the names of symlinks are scanned too
# --------------------------------------------------------------------------

@unittest.skipUnless(POSIX, "needs symlinks")
class LintSymlinkNameTests(unittest.TestCase):
    setUp = part_a.LintP2Tests.setUp
    lint = part_a.LintP2Tests.lint

    def test_codex14_explicit_symlink_name_is_scanned(self):
        link = self.root / (EMAIL + ".md")
        os.symlink("README.md", link)
        code, data = self.lint(str(link))
        self.assertEqual(code, 1)
        self.assertEqual([f["rule"] for f in data["findings"]], ["privacy-email-address"])
        self.assertEqual((data["mode"], data["skipped"].get("symlink")), ("paths", 1))

    def test_codex14_symlinked_folder_name_in_a_walk_is_scanned(self):
        os.symlink("sub", self.root / ("team-" + EMAIL))
        for args in ([], [str(self.root)]):  # the walk (no git) and a folder argument
            with self.subTest(args=args):
                code, data = self.lint(*args)
                self.assertEqual(code, 1)
                self.assertEqual([f["rule"] for f in data["findings"]],
                                 ["privacy-email-address"])
                self.assertEqual(data["skipped"].get("symlink"), 1)


# --------------------------------------------------------------------------
# Codex 13 and 15: what the guides promise is true, and every path they name exists
# --------------------------------------------------------------------------

def _doc(rel):
    return " ".join((ROOT / rel).read_text(encoding="utf-8").split())


class GuideTests(S4Vault):
    def test_codex13_changed_held_proposal_is_held_again(self):
        rel = self.proposal("acme-one", [APPEND], mode="review_hold")
        self.assertEqual(self.run_json()[0], 0)
        self.assertEqual(self.status_of(rel), "status: held")
        text = self.read(rel).decode().replace("status: held", "status: pending")
        self.write(rel, text.replace("mode: review_hold", "mode: auto_apply"))
        original = self.read(PROJECT)
        code, data = self.run_json()
        self.assertEqual((code, data["results"][0]["status"]), (0, "held"))
        self.assertIn({"rule": "hold-after-hold", "op": None}, data["results"][0]["findings"])
        self.assertEqual(self.read(PROJECT), original)
        code, data = self.run_json("--proposal", rel, "--approve", "acme-one",
                                   "--approved-by", "alex")
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))

    def test_codex13_guides_make_no_false_promises(self):
        obsidian = _doc("docs/setup-obsidian-sync.md")
        self.assertNotIn("keep the two paths apart", obsidian)
        self.assertIn("one sync method for the whole vault", obsidian)
        self.assertNotIn("they only matter on the publisher machine", obsidian)
        self.assertIn("`config-missing`", obsidian)
        self.assertIn("a leftover `.tmp-publish-*` elsewhere", obsidian)
        self.assertIn("`hold-after-hold`", obsidian)
        hosts = _doc("docs/agent-hosts.md")
        self.assertNotIn("hand-written", hosts)
        self.assertNotIn("preferably", hosts)
        self.assertNotIn("(nothing written)", hosts)
        self.assertIn("may have been published", hosts)
        self.assertNotIn("(exit 1, nothing written)", _doc("skill/brain/SKILL.md"))
        self.assertIn("may have been published", _doc("skill/brain/SKILL.md"))

    def test_codex15_every_documented_path_and_command_is_real(self):
        self.assertIn("Their root, `examples/vault-sample/`, carries a `.brain-examples`",
                      _doc("docs/intake-spec.md"))
        self.assertTrue((ROOT / "examples" / "vault-sample" / ".brain-examples").is_file())
        lint = next(line for line in (ROOT / "docs" / "privacy.md").read_text("utf-8")
                    .splitlines() if "# just these files or folders" in line)
        for arg in lint.split("#")[0].split()[2:]:
            self.assertTrue((ROOT / arg).exists(), arg)
        git_doc = _doc("docs/setup-git-sync.md")
        self.assertNotIn(" `tools/brain_publish.py --vault", git_doc)
        self.assertIn("`python3 path/to/shared-brain/tools/brain_publish.py --vault ~/my-brain"
                      " --dry-run`", git_doc)
        self.assertIn("mkdir -p ~/brain-backups tar -czf ~/brain-backups/",
                      _doc("docs/setup-obsidian-sync.md"))
        note = _doc("vault-template/projects/example-acme-website.md")
        self.assertIn("remove the links to it from `Current State.md` and `_index/projects.md`",
                      note)


# --------------------------------------------------------------------------
# Codex 3: folders are made, and notes staged, only inside the vault
# --------------------------------------------------------------------------

class PublisherFolderTests(S4Vault):
    def setUp(self):
        super().setUp()
        self.made = self.path("projects/launch")
        self.outside = os.path.join(self.base, "outside-projects")

    def test_codex3_parent_moved_before_mkdir_leaves_nothing_outside(self):
        self.proposal("acme-launch", [NESTED])
        projects = self.path("projects")
        real_mkdir, real_write = os.mkdir, bp._write_all
        staged_outside = []

        def move_then_mkdir(path, mode=0o777, **kw):
            if path == "launch" and not os.path.exists(self.outside):
                os.rename(projects, self.outside)
                shutil.copytree(self.outside, projects)
            return real_mkdir(path, mode, **kw)

        def write_all(fd, data):
            real_write(fd, data)
            if os.path.isdir(self.outside):
                for _, _, files in os.walk(self.outside):
                    staged_outside.extend(n for n in files if n.startswith(bp.TMP_PREFIX))

        with mock.patch.object(bp.os, "mkdir", move_then_mkdir), \
                mock.patch.object(bp, "_write_all", write_all):
            code, data = self.run_json()
        self.assertNotEqual(data["results"][0]["status"], "applied")
        self.assertIn({"rule": "target-moved", "op": None}, data["results"][0]["findings"])
        self.assertEqual(staged_outside, [])
        self.assertFalse(os.path.exists(os.path.join(self.outside, "launch")))
        self.assertFalse(os.path.exists(self.made))
        self.assertEqual(code, 1)

    def test_codex3_folder_replaced_between_mkdir_and_open_is_never_removed(self):
        self.proposal("acme-launch", [NESTED])
        real_mkdir, real_open = os.mkdir, os.open
        state = {"made": False, "swapped": False}

        def mkdir(path, mode=0o777, **kw):
            real_mkdir(path, mode, **kw)
            state["made"] = state["made"] or path == "launch"

        def open_(path, flags, mode=0o777, **kw):
            if path == "launch" and state["made"] and not state["swapped"]:
                state["swapped"] = True
                os.rename(self.made, self.made + "-moved")
                real_mkdir(self.made)  # Sam's empty folder: rmdir() would remove it
            return real_open(path, flags, mode, **kw)

        with mock.patch.object(bp.os, "mkdir", mkdir), mock.patch.object(bp.os, "open", open_):
            code, data = self.run_json()
        self.assertTrue(state["swapped"])
        self.assertEqual(code, 2)
        self.assertIn(("projects/launch", "rollback-conflict"), _saved(data)[0])
        self.assertTrue(os.path.isdir(self.made))  # the replacement is still there

    def test_codex3_failed_reopen_of_a_new_folder_is_still_rolled_back(self):
        self.proposal("acme-launch", [NESTED])
        real_mkdir, real_open = os.mkdir, os.open
        state = {"made": False, "failed": False}

        def mkdir(path, mode=0o777, **kw):
            real_mkdir(path, mode, **kw)
            state["made"] = state["made"] or path == "launch"

        def open_(path, flags, mode=0o777, **kw):
            if path == "launch" and state["made"] and not state["failed"]:
                state["failed"] = True
                raise OSError(errno.EIO, "injected")
            return real_open(path, flags, mode, **kw)

        with mock.patch.object(bp.os, "mkdir", mkdir), mock.patch.object(bp.os, "open", open_):
            code, data = self.run_json()
        self.assertTrue(state["failed"])
        self.assertEqual((code, data["findings"]), (1, []))
        self.assertFalse(os.path.exists(self.made))


# --------------------------------------------------------------------------
# Codex 2, 4, 10: the intake writer
# --------------------------------------------------------------------------

@unittest.skipUnless(POSIX and bv.DIR_FD_WALK, "needs dir_fd")
class IntakeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = os.path.realpath(tmp.name)
        self.vault = os.path.join(self.base, "vault")
        shutil.copytree(ROOT / "vault-template", self.vault)
        self.args = ["--vault", self.vault, "--agent", "coder", "--scope", "projects/acme",
                     "--source", "Launch checklist", "--date", "2026-01-15",
                     "--event-id", EID]
        self.name = "2026-01-15-" + EID + "-coder.md"
        self.final = os.path.join(self.vault, "intake", self.name)

    def run_cli(self, fmt="json"):
        code, out, err = quiet(bni.main, self.args + ["--format", fmt])
        self.assertNotIn("Traceback", out + err)
        self.assertNotIn("internal error", err)
        if fmt == "json":
            return code, json.loads(out), err
        return code, out, err

    def sams_file(self):
        other = os.path.join(self.vault, "intake", ".sam")
        Path(other).write_text("Replacement by Sam.\n", encoding="utf-8")
        os.rename(other, self.final)

    def test_codex2_a_replacement_is_never_removed(self):
        """The removal is only ever authorized by the staged file's own identity: a
        replacement seen by a later look at the name is never taken for this run's."""
        real_ident = bni.Intake.ident
        replaced = []

        def replace_then_ident(intake, name):
            if name == self.name and os.path.exists(self.final) and not replaced:
                replaced.append(name)
                self.sams_file()
            return real_ident(intake, name)

        with mock.patch.object(bni, "_read_back", side_effect=OSError(errno.EIO, "x")), \
                mock.patch.object(bni.Intake, "ident", replace_then_ident):
            code, data, _ = self.run_cli()
        self.assertEqual((code, data["status"]), (1, "refused"))
        if replaced:  # whenever Sam's file arrived, it must still be there
            self.assertEqual(Path(self.final).read_text("utf-8"), "Replacement by Sam.\n")
        else:
            self.assertFalse(os.path.exists(self.final))

    def test_codex2_replacement_right_after_the_look_is_left_alone(self):
        real_stat = bni.Intake.stat
        state = {"linked": False, "done": False}
        real_link = bni.Intake.link

        def link(intake, src, dst):
            real_link(intake, src, dst)
            state["linked"] = True

        def stat_then_replace(intake, name):
            st = real_stat(intake, name)
            if name == self.name and state["linked"] and not state["done"]:
                state["done"] = True
                self.sams_file()
            return st

        with mock.patch.object(bni, "_read_back", side_effect=OSError(errno.EIO, "x")), \
                mock.patch.object(bni.Intake, "link", link), \
                mock.patch.object(bni.Intake, "stat", stat_then_replace):
            code, data, _ = self.run_cli()
        self.assertEqual((code, data["status"]), (1, "refused"))
        self.assertEqual(Path(self.final).read_text("utf-8"), "Replacement by Sam.\n")

    def move_intake(self):
        intake = os.path.join(self.vault, "intake")
        self.outside = os.path.join(self.base, "outside-intake")
        os.rename(intake, self.outside)
        os.mkdir(intake)

    def assert_moved_and_nothing_written(self, code, data):
        self.assertEqual((code, data["status"]), (1, "refused"))
        self.assertEqual([f["rule"] for f in data["findings"]], ["intake-moved"])
        self.assertFalse(os.path.exists(self.final))
        self.assertEqual([n for n in os.listdir(self.outside) if n.endswith("-coder.md")
                          or n.startswith(".tmp-")], [])

    def test_codex4_intake_moved_before_the_lock_is_never_written(self):
        real = bni.Intake.lock

        def move_then_lock(intake, rel):
            self.move_intake()
            real(intake, rel)

        with mock.patch.object(bni.Intake, "lock", move_then_lock):
            code, data, _ = self.run_cli()
        self.assert_moved_and_nothing_written(code, data)

    def test_codex4_intake_moved_right_before_the_link_is_never_written(self):
        real = bni.Intake.holds

        def move_then_check(intake, name, ident):
            found = real(intake, name, ident)
            self.move_intake()
            return found

        with mock.patch.object(bni.Intake, "holds", move_then_check):
            code, data, _ = self.run_cli()
        self.assert_moved_and_nothing_written(code, data)

    def test_codex10_failed_look_after_the_link_is_not_nothing_written(self):
        real_stat, real_link = bni.Intake.stat, bni.Intake.link
        state = {"linked": False}

        def link(intake, src, dst):
            real_link(intake, src, dst)
            state["linked"] = True

        def stat(intake, name):
            if name == self.name and state["linked"]:
                raise OSError(errno.EIO, "injected")
            return real_stat(intake, name)

        with mock.patch.object(bni.Intake, "link", link), \
                mock.patch.object(bni.Intake, "stat", stat):
            code, _, err = self.run_cli("text")
        self.assertEqual(code, 1)
        self.assertTrue(os.path.exists(self.final))
        self.assertNotIn("nothing written", err)
        self.assertIn("may have been published", err)

    def test_codex10_cleanup_warning_survives_a_refusal(self):
        real = os.unlink

        def unlink(path, *a, **kw):
            if str(path).startswith(".tmp-"):
                raise OSError(errno.EIO, "injected")
            return real(path, *a, **kw)

        with mock.patch.object(bni, "_read_back", side_effect=OSError(errno.EIO, "x")), \
                mock.patch.object(bni.os, "unlink", unlink):
            code, data, _ = self.run_cli()
        self.assertEqual(code, 1)
        self.assertEqual(sorted(f["rule"] for f in data["findings"]),
                         ["cleanup-failed", "file-error"])


if __name__ == "__main__":
    unittest.main()
