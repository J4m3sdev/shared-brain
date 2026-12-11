"""Slice 4 part A: carried-over hardening from the slice 3 re-audit (R1 to R9, plus the
cheap P2/P3 items). One named regression test (or more) per item; each fails on the
slice 3 code. Fake data only; private-looking values are built at runtime."""

import errno
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _util  # noqa: F401
import brain_lint_privacy as blp
import brain_new_intake as bni
import brain_publish as bp
import brain_validate as bv
from test_publish import APPEND, EID, INTAKE_NAME, NOTE, PROJECT, ROOT
from test_slice3_fix_round import CREATE, GIT, POSIX, FixVault, quiet

AT = "@"
EMAIL = "sam.ops" + AT + "acme-mail" + ".example"
KEY = "s" + "k-" + "a" * 22  # matches the api-key pattern on its own
SLACK = "xo" + "xb-" + "1234567890ab"  # matches the slack-token pattern
FIX = ROOT / "tests" / "fixtures" / "proposals"
CLAIMS_TABLE = ("\n| claim | verification | source | learned_on | true_as_of | quote |"
                " disposition |\n| --- | --- | --- | --- | --- | --- | --- |\n"
                "| x | contradiction | y | 2026-01-15 | 2026-01-15 | \"q\" | hold |\n")


def proposal_rules(text, name="2026-01-15-acme-website-status.md"):
    return {f.rule for f in bv.validate_proposal_file(
        "intake/proposals/" + name, text, bv.load_schema("proposal"))}


def valid_proposal():
    return (FIX / "2026-01-15-acme-website-status.md").read_text(encoding="utf-8")


class S4Vault(FixVault):
    def everything(self, *args):
        """(exit code, JSON text, ledger text, receipts text) of one run."""
        code, out, _ = self.publish(*args, "--json")
        ledger = Path(self.path(bp.LEDGER))
        receipts = Path(self.path(bp.RECEIPTS))
        return (code, out, ledger.read_text("utf-8") if ledger.exists() else "",
                receipts.read_text("utf-8") if receipts.exists() else "")

    def vault_rules(self, rel):
        return {f.rule for f in bv.validate_vault(self.vault) if f.path == rel}


# --------------------------------------------------------------------------
# R1: bare \r (and other line separators) in operation text
# --------------------------------------------------------------------------

class R1LineBreakTests(S4Vault):
    def test_r1_lone_cr_status_line_in_create_is_refused(self):
        content = NOTE.replace("category: projects\n", "category: projects\rstatus: active\n")
        rel = self.proposal("acme-launch", [dict(CREATE, content=content)])
        code, data = self.run_json()
        self.assertEqual(code, 1)
        self.assertEqual((data["results"][0]["status"], data["results"][0]["findings"]),
                         ("invalid", [{"rule": "line-break", "op": 0}]))
        self.assertFalse(os.path.exists(self.path(CREATE["path"])))
        self.assertEqual(self.status_of(rel), "status: rejected")

    def test_r1_lone_cr_heading_or_comment_in_append_is_refused(self):
        original = self.read(PROJECT)
        for text in ("ok\r## Other", "- ok `\r<!--\r`", "- a\r~~~", "- a\u2028## b",
                     "- a\x0c## b"):
            with self.subTest(text=text):
                self.assertFalse(bp.append_text_safe(text))
                self.assertIn(("line-break", 0), bp._own_rules([dict(APPEND, text=text)]))
        self.proposal("acme-one", [dict(APPEND, text="ok\r## Other")])
        code, data = self.run_json()
        self.assertEqual(data["results"][0]["findings"], [{"rule": "line-break", "op": 0}])
        self.assertEqual(self.read(PROJECT), original)

    def test_r1_status_hold_sees_every_line_break(self):
        approval = bp.load_policy(bv.VaultRoot(self.vault))["approval"]
        for text in ("- item\r- status: done", "- item\u2029status: done"):
            with self.subTest(text=text):
                reasons = bp._hold_reasons({"mode": "auto_apply"}, [dict(APPEND, text=text)],
                                           ["verified_direct"], approval)
                self.assertIn(("hold-status-change", 0), reasons)

    def test_gemini_p3_5_append_into_mixed_line_endings(self):
        text = ("---\ntitle: X\ndate: 2026-01-15\ntype: project\ncategory: projects\n---\n"
                "\r\n# X\r\n\r\n## A\r\n\r\n- one\r\n\r\n## B\r\n\r\n- two\r\n")
        op = {"op": "append_under_heading", "path": PROJECT, "heading": "## A",
              "text": "- added"}
        self.assertEqual(bp.apply_text_op(text, op, 0),
                         text.replace("- one\r\n", "- one\r\n- added\r\n"))
        with self.assertRaises(bp.Outcome) as caught:
            bp.apply_text_op(text.replace("- two\r\n", "- two\r- three\n"), op, 0)
        self.assertEqual(caught.exception.rules, [("target-markup", 0)])


# --------------------------------------------------------------------------
# R2 (+ Codex 12, Codex 15): nothing private reaches output, ledger, receipts, indexes
# --------------------------------------------------------------------------

class R2PrivacyTests(S4Vault):
    def test_r2_key_after_a_dash_never_reaches_any_sink(self):
        self.assertEqual(bv.scan_privacy("2026-01-16-" + KEY + ".md"), [])  # the old gap
        self.assertTrue(bv.private_name("2026-01-16-" + KEY + ".md"))
        rel = self.proposal(KEY, [APPEND])
        bad_intake = "intake/" + INTAKE_NAME.replace("-coder.md", "-" + KEY + ".md")
        text = self.read(rel).decode().replace("intake_path: intake/" + INTAKE_NAME,
                                               "intake_path: " + bad_intake)
        self.write(rel, text)
        code, out, ledger, receipts = self.everything()
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["results"][0]["path"], bp.REDACTED)
        for sink in (out, ledger, receipts):
            self.assertNotIn(KEY, sink)
        self.assertIn(bp.REDACTED, receipts)
        self.assertEqual(self.vault_rules(bp.RECEIPTS), set())

    def test_r2_long_values_are_never_passed_unscanned(self):
        long_id = "a" * 20005 + "-" + SLACK
        self.assertIsNone(bp._slug(long_id))
        self.assertTrue(bv.private_name("x" * (bv.MAX_NAME_CHARS + 1)))
        line = "x" * bv.MAX_LINE_CHARS + " " + EMAIL
        self.assertEqual(bv.scan_privacy(line), [])  # the validator's own rule: line-too-long
        self.assertEqual(bv.scan_privacy(line, windows=True), [(1, "email-address")])
        uuid = "0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f"
        path = "intake/2026-01-15-" + uuid + "-" + "a" * 20005 + "-" + SLACK + ".md"
        events = bp.recorded_events({"source_events": [
            {"event_id": uuid, "intake_path": path, "source_sha256": "0" * 64}]})
        self.assertEqual(events[0]["intake_path"], bp.REDACTED)
        rel = self.proposal("acme-one", [APPEND])
        self.write(rel, self.read(rel).decode().replace(
            "intake_path: intake/" + INTAKE_NAME, "intake_path: " + path))
        code, out, ledger, receipts = self.everything()
        self.assertEqual(code, 1)
        for sink in (out, ledger, receipts):
            self.assertNotIn(SLACK, sink)
        self.assertEqual(self.vault_rules(bp.RECEIPTS), set())

    def test_r2_private_note_name_is_never_copied_into_an_index(self):
        self.write("projects/" + EMAIL + ".md", NOTE.replace("Acme launch plan", "Mail"))
        index = self.read("_index/projects.md")
        rel = self.proposal("acme-launch", [CREATE])
        code, data = self.run_json()
        self.assertEqual(code, 1)
        self.assertEqual(data["results"][0]["findings"], [{"rule": "index-private", "op": None}])
        self.assertEqual(self.read("_index/projects.md"), index)
        self.assertFalse(os.path.exists(self.path(CREATE["path"])))
        self.assertEqual(self.status_of(rel), "status: rejected")

    def test_r2_legacy_ledger_event_is_redacted_in_receipts(self):
        legacy = "intake/" + INTAKE_NAME.replace("-coder.md", "-" + SLACK + ".md")
        record = {"ts": "2026-01-16T08:00:00Z", "proposal_id": "legacy",
                  "proposal_path": None, "status": "held", "ops": 1, "rules": [],
                  "events": [{"event_id": EID, "intake_path": legacy,
                              "source_sha256": "0" * 64}]}
        self.write(bp.LEDGER, json.dumps(record) + "\n")
        code, out, _, receipts = self.everything()
        self.assertEqual(code, 0, out)
        self.assertNotIn(SLACK, receipts)
        self.assertIn("| " + bp.REDACTED + " |", receipts)
        self.assertEqual(self.vault_rules(bp.RECEIPTS), set())

    def test_codex12_receipt_rows_stay_below_the_line_limit(self):
        event = {"event_id": EID, "intake_path": "intake/" + INTAKE_NAME,
                 "source_sha256": "0" * 64}
        record = {"ts": "2026-01-16T08:00:00Z", "proposal_id": "a" * 255,
                  "proposal_path": None, "status": "invalid", "ops": 1650,
                  "rules": ["index-target"] * 1650, "events": [event],
                  "approved_by": "b" * 255}
        text = bp.render_receipts([record]).decode()
        self.assertTrue(all(len(line) < 4000 for line in text.split("\n")))
        self.assertIn("... (see the ledger)", text)
        self.assertIsNone(bp._slug("c" * 256))

    def test_codex15_list_valued_event_id_is_ledger_invalid(self):
        record = {"ts": "2026-01-16T08:00:00Z", "proposal_id": "x", "proposal_path": None,
                  "status": "held", "ops": 1, "rules": [],
                  "events": [{"event_id": ["x"], "intake_path": bp.REDACTED,
                              "source_sha256": "0" * 64}]}
        self.write(bp.LEDGER, json.dumps(record) + "\n")
        code, out, err = self.publish("--json")
        self.assertEqual(code, 2)
        self.assertNotIn("internal error", err)
        self.assertEqual([f["rule"] for f in json.loads(out)["findings"]], ["ledger-invalid"])


# --------------------------------------------------------------------------
# R3: the publisher never writes what it cannot read back and roll back
# --------------------------------------------------------------------------

class R3SizeTests(S4Vault):
    def test_r3_write_past_one_mib_is_refused_and_the_target_kept(self):
        text = self.read(PROJECT).decode()
        line = "Filler line " + "x" * 1000 + "\n\n"
        count = (bv.MAX_FILE_BYTES - len(text.encode()) - 2000) // len(line)
        grown = text.replace("## Completed and verified",
                             "## Background\n\n" + line * count + "## Completed and verified")
        pad = bv.MAX_FILE_BYTES - 1 - len(grown.encode())
        self.assertTrue(10 < pad < bv.MAX_LINE_CHARS)
        grown = grown.replace("## Completed and verified",
                              "Pad " + "y" * (pad - 6) + "\n\n## Completed and verified")
        self.write(PROJECT, grown)
        self.assertEqual(len(self.read(PROJECT)), bv.MAX_FILE_BYTES - 1)
        self.assertEqual(self.vault_rules(PROJECT), set())
        rel = self.proposal("acme-one", [APPEND])
        code, data = self.run_json()
        self.assertEqual(code, 1)
        self.assertEqual(data["results"][0]["findings"], [{"rule": "file-too-large", "op": 0}])
        self.assertEqual(self.read(PROJECT).decode(), grown)
        self.assertEqual(self.status_of(rel), "status: rejected")

    def test_r3_install_refuses_oversized_data_before_writing(self):
        before = sorted(os.listdir(self.path("projects")))
        with bv.VaultRoot(self.vault) as root:
            journal = bp.Journal(root)
            try:
                with self.assertRaises(bp.Outcome) as caught:
                    journal.write("projects/big.md", b"x" * (bv.MAX_FILE_BYTES + 1))
            finally:
                journal.close()
        self.assertEqual(caught.exception.rules, [("file-too-large", None)])
        self.assertEqual(sorted(os.listdir(self.path("projects"))), before)


# --------------------------------------------------------------------------
# R4: only the ledger decides "already applied"
# --------------------------------------------------------------------------

class R4AppliedTests(S4Vault):
    def test_r4_unvalidated_applied_marker_does_not_suppress(self):
        self.write("intake/proposals/broken.md",
                   "---\nstatus: applied\nproposal_id: acme-one\nsource_events:\n"
                   f"  - event_id: {EID}\n---\n")
        rel = self.proposal("acme-one", [APPEND])
        code, data = self.run_json("--proposal", rel)
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))
        self.assertIn(APPEND["text"].encode(), self.read(PROJECT))

    def test_r4_impossible_applied_ledger_record_refuses_the_run(self):
        rel = self.proposal("acme-one", [APPEND])
        for record in ({"ops": 0, "events": []}, {"ops": 1, "events": []},
                       {"ops": 0, "events": [{"event_id": EID,
                                              "intake_path": "intake/" + INTAKE_NAME,
                                              "source_sha256": "0" * 64}]}):
            with self.subTest(record=record):
                self.write(bp.LEDGER, json.dumps(dict(
                    {"ts": "2026-01-16T08:00:00Z", "proposal_id": "acme-one",
                     "proposal_path": None, "status": "applied", "rules": [],
                     "proposal_sha256": "1" * 64}, **record)) + "\n")
                code, data = self.run_json()
                self.assertEqual(code, 2)
                self.assertEqual([f["rule"] for f in data["findings"]], ["ledger-invalid"])
                self.assertEqual(self.status_of(rel), "status: pending")

    def test_r4_valid_unrecorded_applied_file_holds_instead_of_skipping(self):
        self.proposal("acme-first", [dict(APPEND, text="- first")], status="applied")
        rel = self.proposal("acme-second", [dict(APPEND, text="- second")])
        code, data = self.run_json()
        self.assertEqual(code, 0)
        self.assertEqual((data["results"][0]["status"], data["results"][0]["findings"]),
                         ("held", [{"rule": "hold-unrecorded-applied", "op": None}]))
        self.assertEqual(self.status_of(rel), "status: held")


# --------------------------------------------------------------------------
# R5 (+ Codex 17): the root is pinned the same way in every tool
# --------------------------------------------------------------------------

@unittest.skipUnless(POSIX and bv.DIR_FD_WALK and bp.fcntl is not None, "needs POSIX")
class R5RootTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = os.path.realpath(tmp.name)
        for name in ("one", "two"):
            os.mkdir(os.path.join(self.base, name))
            shutil.copytree(ROOT / "vault-template", os.path.join(self.base, name, "vault"))
        os.mkdir(os.path.join(self.base, "two", "inner"))
        os.symlink(os.path.join(self.base, "two", "inner"),
                   os.path.join(self.base, "one", "alias"))
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)

    def notes(self, name):
        return [n for n in os.listdir(os.path.join(self.base, name, "vault", "intake"))
                if n.endswith("-coder.md")]

    def intake(self, vault, *extra):
        return quiet(bni.main, ["--vault", vault, "--agent", "coder", "--scope",
                                "projects/acme", "--source", "Launch checklist", "--date",
                                "2026-01-15", "--event-id", EID, *extra])

    def test_r5_symlink_then_dotdot_never_picks_another_vault(self):
        given = os.path.join(self.base, "one", "alias", "..", "vault")
        code, out, err = self.intake(given)
        self.assertNotEqual(code, 0)
        self.assertNotIn("Traceback", out + err)
        self.assertEqual((self.notes("one"), self.notes("two")), ([], []))
        self.assertEqual(quiet(bp.main, ["--vault", given, "--dry-run"])[0], 2)

    def test_codex17_parent_relative_vault_works_in_every_tool(self):
        os.chdir(os.path.join(self.base, "one", "alias"))  # physically two/inner
        with mock.patch.dict(os.environ, {"PWD": os.getcwd()}):
            self.assertEqual(quiet(bv.main, ["../vault", "--strict"])[0], 0)
            self.assertEqual(quiet(bp.main, ["--vault", "../vault", "--dry-run"])[0], 0)
            code, out, err = self.intake("../vault")
        self.assertEqual(code, 0, out + err)
        self.assertEqual((self.notes("one"), len(self.notes("two"))), ([], 1))
        with self.assertRaises(OSError):
            bv.VaultRoot("../vault/projects/..")


# --------------------------------------------------------------------------
# R6: link destinations with nested parentheses cannot mask live markup
# --------------------------------------------------------------------------

class R6LinkDestinationTests(unittest.TestCase):
    def test_r6_nested_parens_or_titles_cannot_mask_markup(self):
        for line, rule in (("[Acme](a(b)c`) <div hidden> `", "html-block"),
                           ("[Acme](https://example.test/p(1)`) <!-- `", "html-comment"),
                           ('[Acme](https://example.test "a)b`") %' + '% `',
                            "obsidian-comment"),
                           ("[Acme](<a`b>) <div> `", "html-block"),
                           ("[Acme](a(b`c <div> `", "html-block")):
            with self.subTest(line=line):
                self.assertIn(rule, {f.rule for f in bv._html_findings("x", line, 1, "error")})
                self.assertFalse(bp.append_text_safe("- " + line))
        for line in ("[x](a(b)c) and `<br>`", '[x](y "t") `<br>`', "Use `<div>` here."):
            with self.subTest(line=line):
                self.assertEqual(bv._html_findings("x", line, 1, "error"), [])


# --------------------------------------------------------------------------
# R7 (+ Gemini create-exists note): staging substitution never loses content
# --------------------------------------------------------------------------

def _swap_tmp(dir_fd, src):
    os.unlink(src, dir_fd=dir_fd)
    fd = os.open(src, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644, dir_fd=dir_fd)
    os.write(fd, b"foreign\n")
    os.close(fd)


class R7StagingTests(S4Vault):
    def test_r7_tmp_swapped_while_staging_keeps_the_original(self):
        rel = self.proposal("acme-one", [APPEND])
        original = self.read(PROJECT)
        real = os.fchmod
        projects = self.path("projects")

        def swap_after_chmod(fd, mode):
            real(fd, mode)
            for name in os.listdir(projects):
                if name.startswith(bp.TMP_PREFIX):
                    os.unlink(os.path.join(projects, name))
                    Path(projects, name).write_bytes(b"foreign\n")

        with mock.patch.object(bp.os, "fchmod", swap_after_chmod):
            code, data = self.run_json()
        self.assertEqual(code, 1)
        self.assertEqual(data["results"][0]["findings"],
                         [{"rule": "staging-changed", "op": None}])
        self.assertEqual(data["findings"], [])
        self.assertEqual(self.read(PROJECT), original)
        self.assertEqual(self.status_of(rel), "status: rejected")

    def test_r7_tmp_swapped_at_the_rename_keeps_the_original(self):
        # Fix round (Codex 1): what a swapped rename brought in is no longer overwritten
        # (it cannot be told apart from a later replacement); it is left alone, reported
        # as rollback-conflict, and the original bytes are kept in _meta/ (rollback-saved).
        rel = self.proposal("acme-one", [APPEND])
        original = self.read(PROJECT)
        real = os.rename
        calls = []

        def swap_then_rename(src, dst, **kw):
            if not calls:
                _swap_tmp(kw["src_dir_fd"], src)
            calls.append(dst)
            return real(src, dst, **kw)

        with mock.patch.object(bp.os, "rename", swap_then_rename):
            code, data = self.run_json()
        self.assertEqual(code, 2)
        found = [(f["path"], f["rule"]) for f in data["findings"]]
        self.assertEqual(found[0], (PROJECT, "rollback-conflict"))
        self.assertEqual(found[1][1], "rollback-saved")
        self.assertEqual(self.read(found[1][0]), original)
        self.assertEqual(self.read(PROJECT), b"foreign\n")
        self.assertEqual(self.status_of(rel), "status: pending")

    def test_gemini_create_taken_at_the_link_is_stale_not_a_conflict(self):
        self.proposal("acme-launch", [CREATE])
        real = os.link
        target = self.path(CREATE["path"])

        def taken_then_link(src, dst, **kw):
            Path(target).write_text("Written by Sam meanwhile.\n", encoding="utf-8")
            return real(src, dst, **kw)

        with mock.patch.object(bp.os, "link", taken_then_link):
            code, data = self.run_json()
        self.assertEqual(code, 1)
        self.assertEqual((data["results"][0]["status"], data["findings"]),
                         ("stale_hash", []))
        self.assertEqual(Path(target).read_text("utf-8"), "Written by Sam meanwhile.\n")


@unittest.skipUnless(POSIX and bv.DIR_FD_WALK, "needs dir_fd")
class R7IntakeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vault = os.path.join(os.path.realpath(tmp.name), "vault")
        shutil.copytree(ROOT / "vault-template", self.vault)
        self.args = ["--vault", self.vault, "--agent", "coder", "--scope", "projects/acme",
                     "--source", "Launch checklist", "--date", "2026-01-15",
                     "--event-id", EID, "--format", "json"]
        self.final = os.path.join(self.vault, "intake", "2026-01-15-" + EID + "-coder.md")

    def run_cli(self):
        code, out, err = quiet(bni.main, self.args)
        self.assertNotIn("Traceback", out + err)
        self.assertNotIn("internal error", err)
        return code, (json.loads(out) if out.strip().startswith("{") else None), err

    def test_r7_intake_never_removes_a_replacement(self):
        real = os.link

        def link_then_replace(src, dst, **kw):
            real(src, dst, **kw)
            other = os.path.join(self.vault, "intake", ".other")
            Path(other).write_text("Replacement by Sam.\n", encoding="utf-8")
            os.rename(other, self.final)

        with mock.patch.object(bni.os, "link", link_then_replace):
            code, data, _ = self.run_cli()
        self.assertEqual((code, data["status"]), (1, "refused"))
        self.assertEqual(Path(self.final).read_text("utf-8"), "Replacement by Sam.\n")

    def test_codex16_read_back_error_is_a_clean_refusal(self):
        with mock.patch.object(bni, "_read_back", side_effect=OSError(errno.EIO, "x")):
            code, data, _ = self.run_cli()
        self.assertEqual((code, data["status"]), (1, "refused"))
        self.assertEqual([f["rule"] for f in data["findings"]], ["file-error"])
        self.assertFalse(os.path.exists(self.final))

    def test_codex16_staging_failure_reports_a_failed_cleanup(self):
        real = os.unlink

        def unlink(path, *a, **kw):
            if str(path).startswith(".tmp-"):
                raise OSError(errno.EIO, "injected")
            return real(path, *a, **kw)

        with mock.patch.object(bni, "_write_all", side_effect=OSError(errno.ENOSPC, "x")), \
                mock.patch.object(bni.os, "unlink", unlink):
            code, data, _ = self.run_cli()
        self.assertEqual(code, 1)
        self.assertEqual(sorted(f["rule"] for f in data["findings"]),
                         ["cleanup-failed", "file-error"])

    def test_codex18_interrupt_right_after_the_link_is_not_nothing_published(self):
        real = bni.Intake.link

        def link_then_interrupt(intake, src, dst):
            real(intake, src, dst)
            raise KeyboardInterrupt

        with mock.patch.object(bni.Intake, "link", link_then_interrupt):
            code, _, err = self.run_cli()
        self.assertEqual(code, bni.EXIT_INTERRUPTED)
        self.assertNotIn("no note was published", err)
        self.assertIn("may have been published", err)


# --------------------------------------------------------------------------
# R8: a moved folder is never success, and a rollback never removes a replacement
# --------------------------------------------------------------------------

class R8MovedFolderTests(S4Vault):
    def test_r8_folder_moved_after_install_is_not_applied(self):
        rel = self.proposal("acme-launch", [CREATE])
        projects = self.path("projects")
        real = bp.render_index

        def move_then_render(root, category):
            if not os.path.exists(projects + "-moved"):
                os.rename(projects, projects + "-moved")
                shutil.copytree(projects + "-moved", projects,
                                ignore=shutil.ignore_patterns("acme-launch.md"))
            return real(root, category)

        with mock.patch.object(bp, "render_index", move_then_render):
            code, data = self.run_json()
        self.assertEqual(code, 2)
        self.assertNotEqual(data["results"][0]["status"], "applied")
        self.assertIn((CREATE["path"], "rollback-conflict"),
                      [(f["path"], f["rule"]) for f in data["findings"]])
        self.assertFalse(os.path.exists(self.path(CREATE["path"])))
        self.assertEqual(self.status_of(rel), "status: pending")

    def test_r8_rollback_never_removes_a_replacement_folder(self):
        op = dict(CREATE, path="projects/launch/acme-launch.md")
        self.proposal("acme-launch", [op])
        made = self.path("projects/launch")
        real = bp.Publisher.audit
        calls = []

        def swap_then_fail(publisher):
            calls.append(1)
            if len(calls) == 2:
                os.rename(made, made + "-moved")
                os.mkdir(made)
                Path(made, "keep.md").write_text("Sam's folder.\n", encoding="utf-8")
                os.remove(os.path.join(made, "keep.md"))  # empty: rmdir would succeed
                raise OSError(errno.EIO, "injected")
            return real(publisher)

        with mock.patch.object(bp.Publisher, "audit", swap_then_fail):
            code, data = self.run_json()
        self.assertEqual(code, 2)
        self.assertIn(("projects/launch", "rollback-conflict"),
                      [(f["path"], f["rule"]) for f in data["findings"]])
        self.assertTrue(os.path.isdir(made))  # the replacement is still there


# --------------------------------------------------------------------------
# R9: equivalent Claims headings and headings inside containers
# --------------------------------------------------------------------------

class R9HeadingTests(unittest.TestCase):
    def test_r9_equivalent_claims_headings_are_duplicates(self):
        valid = valid_proposal()
        self.assertEqual(proposal_rules(valid), set())
        for heading in ("## Claims &amp; Provenance", "## Claims \\& Provenance",
                        "## Claims &#38; Provenance", "## Claims &#x26; Provenance",
                        "## claims & provenance", "## *Claims* &  Provenance"):
            with self.subTest(heading=heading):
                self.assertIn("duplicate-section",
                              proposal_rules(valid + "\n" + heading + "\n" + CLAIMS_TABLE))
        only = valid.replace("## Claims & Provenance", "## Claims &amp; Provenance")
        self.assertEqual(proposal_rules(only), set())  # it is the Claims section
        self.assertEqual(bp.claim_levels(only), bp.claim_levels(valid))

    def test_r9_headings_inside_containers_are_rejected(self):
        valid = valid_proposal()
        for extra, rule in ((">   > ## Claims & Provenance", "ambiguous-heading"),
                            ("- Note:\n    ## Claims & Provenance", "ambiguous-heading"),
                            ("> Claims & Provenance\n> ---", "setext-heading"),
                            ("- Note:\n    Claims & Provenance\n    ---", "setext-heading")):
            with self.subTest(extra=extra):
                self.assertIn(rule, proposal_rules(valid + "\n" + extra + "\n" + CLAIMS_TABLE))
        for extra in ("- a\n- b", "> quote\n>\n> ---", "- a\n\n  more text"):
            with self.subTest(extra=extra):
                self.assertEqual(proposal_rules(valid + "\n" + extra + "\n"), set())


# --------------------------------------------------------------------------
# Cheap P2/P3 items
# --------------------------------------------------------------------------

class CheapP2Tests(S4Vault):
    def test_codex14_tab_and_space_marker_code_in_operations(self):
        valid = valid_proposal()
        for extra in ('-\t  {"operations": []}', '>\t  {"operations": []}',
                      '-\t    {"operations": []}'):
            with self.subTest(extra=extra):
                text = valid.replace("## Operations\n", "## Operations\n\n" + extra + "\n\n")
                self.assertIn("operations-block", proposal_rules(text))
        prose = valid.replace("## Operations\n", "## Operations\n\n-\tNote: one block.\n\n")
        self.assertEqual(proposal_rules(prose), set())

    def test_codex11_uninspectable_entry_fails_the_index(self):
        rel = self.proposal("acme-launch", [CREATE])
        index = self.read("_index/projects.md")
        real = bv._entry_kind

        def kind(entry):
            return "error" if entry.name == "example-acme-website.md" else real(entry)

        with mock.patch.object(bv, "_entry_kind", kind):
            code, data = self.run_json()
        self.assertEqual(code, 1)
        self.assertEqual(data["results"][0]["findings"],
                         [{"rule": "index-unreadable", "op": None}])
        self.assertEqual(self.read("_index/projects.md"), index)
        self.assertEqual(self.status_of(rel), "status: rejected")

    def test_codex10_failed_status_write_is_retried(self):
        rel = self.proposal("acme-one", [APPEND], mode="review_hold")
        real = bp.write_file
        calls = []

        def fail_once(root, path, data, expect):
            calls.append(path)
            if len(calls) == 1:
                raise OSError(errno.EIO, "injected")
            return real(root, path, data, expect)

        with mock.patch.object(bp, "write_file", fail_once):
            self.assertEqual(self.run_json()[0], 0)
        self.assertEqual(self.status_of(rel), "status: pending")
        self.assertEqual(self.ledger()[-1]["rules"], ["hold-mode", "status-not-updated"])
        self.assertEqual(self.run_json()[0], 0)
        self.assertEqual(self.status_of(rel), "status: held")
        self.assertEqual(self.ledger()[-1]["rules"], ["hold-mode"])
        self.assertEqual(self.run_json()[0], 0)
        self.assertEqual(len(self.ledger()), 2)  # nothing new to record
        code, data = self.run_json("--proposal", rel, "--approve", "acme-one",
                                   "--approved-by", "alex")
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))

    def test_codex10_unreadable_proposal_is_recorded_once(self):
        self.write("intake/proposals/2026-01-16-big.md", "x" * (bv.MAX_FILE_BYTES + 1))
        self.assertEqual(self.run_json()[0], 1)
        self.assertEqual(self.run_json()[0], 1)
        self.assertEqual([r["rules"] for r in self.ledger()], [["file-too-large"]])

    def test_codex19_ledger_folder_sync_failure_says_the_receipt_is_there(self):
        self.proposal("acme-one", [APPEND])
        meta = os.stat(self.path("_meta"))
        real = bp._sync_dir

        def sync(fd):
            st = os.fstat(fd)
            if (st.st_dev, st.st_ino) == (meta.st_dev, meta.st_ino):
                raise OSError(errno.EIO, "injected")
            return real(fd)

        with mock.patch.object(bp, "_sync_dir", sync):
            code, data = self.run_json()
        self.assertEqual(code, 2)
        self.assertEqual([f["rule"] for f in data["findings"]], ["ledger-sync-failed"])
        self.assertEqual([r["status"] for r in self.ledger()], ["applied"])


class LintP2Tests(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for key in [k for k in os.environ if k.startswith("GIT_")]:
            del os.environ[key]
        os.environ.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(os.path.realpath(tmp.name))
        self.root = self.base / "repo"
        (self.root / "sub").mkdir(parents=True)
        (self.root / "README.md").write_text("# Acme\n", encoding="utf-8")

    def git(self, *args):
        if GIT is None:
            self.skipTest("git is not installed")
        subprocess.run(["git", *args], cwd=self.root, capture_output=True, check=True)

    def lint(self, *args):
        code, out, err = quiet(blp.main, ["--root", str(self.root), "--json", *args])
        self.assertNotIn("Traceback", out + err)
        self.assertNotIn(EMAIL, out + err)
        return code, json.loads(out) if out else None

    @unittest.skipUnless(POSIX, "needs symlinks")
    def test_codex13_deny_file_through_symlink_then_dotdot_is_inside(self):
        os.symlink(self.root / "sub", self.base / "alias")
        given = os.path.join(str(self.base / "alias"), "..", "deny.txt")
        self.assertEqual(blp._inside(given, str(self.root)), "deny.txt")
        self.git("init", "-q")
        (self.root / ".gitignore").write_text(blp.DENY_FILE + "\n", encoding="utf-8")
        (self.root / "deny.txt").write_text("term\n", encoding="utf-8")
        self.git("add", "-f", "deny.txt")
        code, data = self.lint("--deny-file", given)
        self.assertEqual(code, 2)
        self.assertEqual([e["rule"] for e in data["errors"]], ["deny-file-tracked"])

    @unittest.skipUnless(POSIX, "needs symlinks")
    def test_codex13_staged_symlink_and_large_blob_names_are_scanned(self):
        self.git("init", "-q")
        (self.root / ".gitignore").write_text(blp.DENY_FILE + "\n", encoding="utf-8")
        os.symlink("README.md", self.root / (EMAIL + ".md"))
        (self.root / ("big-" + EMAIL + ".md")).write_bytes(b"x" * (bv.MAX_FILE_BYTES + 1))
        self.git("add", "-A")
        code, data = self.lint("--staged")
        self.assertEqual(code, 1)
        self.assertEqual([f["rule"] for f in data["findings"]],
                         ["privacy-email-address"] * 2)
        self.assertEqual((data["skipped"]["symlink"], data["skipped"]["too-large"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
