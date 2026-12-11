"""Slice 3 consolidated fix round: a regression test for every fixed audit finding
(Codex 1-23 and Gemini 1-10 on 4f95473). Fake data only; private-looking values are
built at runtime."""

import contextlib
import errno
import inspect
import io
import json
import os
import re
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
from test_publish import APPEND, EID, EID2, INTAKE_NAME, NOTE, PROJECT, REPLACE, Vault
from test_publish import snapshot as snap

AT = "@"
EMAIL = "sam.ops" + AT + "acme-mail" + ".example"
PRIVATE_SLUG = "xo" + "xb-" + "acmeproposal1"  # matches the slack-token pattern
PRIVATE_AGENT = "xo" + "xp-" + "1234567890ab"  # matches the slack-token pattern
POSIX = os.name != "nt"
GIT = shutil.which("git")
CREATE = {"op": "create_file", "path": "projects/acme-launch.md", "content": NOTE}


def quiet(fn, *args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = fn(*args)
    return code, out.getvalue(), err.getvalue()


@unittest.skipUnless(POSIX and bv.DIR_FD_WALK and bp.fcntl is not None, "needs POSIX")
class FixVault(Vault):
    def run_json(self, *args):
        code, out, err = self.publish(*args, "--json")
        return code, json.loads(out)

    def status_of(self, rel):
        return next(line for line in self.read(rel).decode().splitlines()
                    if line.startswith("status:"))


# --------------------------------------------------------------------------
# Codex 1: root pinning, moved folders
# --------------------------------------------------------------------------

class RootTests(FixVault):
    def test_trailing_slash_or_dot_cannot_redirect_the_root(self):
        other = os.path.join(self.base, "other")
        shutil.copytree(self.vault, other)
        self.proposal("acme-launch", [CREATE])
        shutil.copytree(self.vault, other, dirs_exist_ok=True)
        before = snap(other)
        real = bv.vault_root_symlink
        for suffix in ("/", "/.", "/./"):
            with self.subTest(suffix=suffix):
                moved = self.vault + "-moved"

                def swap(given, real=real, moved=moved):
                    found = real(given)
                    os.rename(self.vault, moved)
                    os.symlink(other, self.vault)
                    return found

                with mock.patch.object(bv, "vault_root_symlink", swap):
                    code, out, _ = quiet(bp.main, ["--vault", self.vault + suffix])
                self.assertEqual(code, 2, out)
                self.assertIn("[symlink]", out)
                self.assertEqual(snap(other), before)
                os.remove(self.vault)
                os.rename(moved, self.vault)

    def test_dotdot_after_a_name_is_refused(self):
        with self.assertRaises(OSError):
            bv.VaultRoot(os.path.join(self.vault, "projects", ".."))
        cwd = os.getcwd()
        try:
            os.chdir(os.path.join(self.vault, "projects"))
            with bv.VaultRoot("..") as root:
                self.assertEqual(os.path.basename(root.path), "vault")
        finally:
            os.chdir(cwd)

    def test_root_identity_is_checked(self):
        real_lstat = os.lstat
        other = os.path.join(self.base, "other")
        os.mkdir(other)
        with mock.patch.object(bv.os, "lstat",
                               lambda p, *a, **k: real_lstat(other if p == self.vault else p)):
            with self.assertRaises(OSError):
                bv.VaultRoot(self.vault)

    def test_folder_moved_during_a_write_is_noticed(self):
        rel = self.proposal("acme-launch", [CREATE])
        before = snap(self.vault)
        real = os.fchmod
        projects = self.path("projects")

        def move_then_chmod(fd, mode):
            real(fd, mode)
            if not os.path.exists(projects + "-moved"):
                os.rename(projects, projects + "-moved")
                shutil.copytree(projects + "-moved", projects,
                                ignore=shutil.ignore_patterns(bp.TMP_PREFIX + "*"))

        with mock.patch.object(bp.os, "fchmod", move_then_chmod):
            code, data = self.run_json()
        self.assertEqual(code, 1)
        self.assertEqual(data["results"][0]["findings"], [{"rule": "target-moved", "op": None}])
        self.assertFalse(os.path.exists(self.path("projects/acme-launch.md")))
        self.assertFalse(os.path.exists(self.path("projects-moved/acme-launch.md")))
        shutil.rmtree(projects + "-moved")
        self.assert_untouched(before, [rel])


# --------------------------------------------------------------------------
# Codex 2: append_under_heading only in the body, inert text, status holds
# --------------------------------------------------------------------------

class AppendTests(FixVault):
    def test_heading_in_frontmatter_is_never_matched(self):
        text = self.read(PROJECT).decode()
        self.write(PROJECT, text.replace("---\n", "---\n## State\n", 1))
        self.assertEqual(bv.parse_frontmatter(self.read(PROJECT).decode())[0]["type"],
                         "project")
        rel = self.proposal("acme-state", [dict(APPEND, heading="## State",
                                                text="- done")])
        before = snap(self.vault)
        code, data = self.run_json()
        self.assertEqual((code, data["results"][0]["status"]), (1, "apply_failed"))
        self.assertEqual(data["results"][0]["findings"], [{"rule": "heading-count", "op": 0}])
        self.assert_untouched(before, [rel])

    def test_unsafe_appended_text_is_invalid(self):
        for name, text in (("comment", "- a <!" + "-- hidden"), ("close", "x -" + "-> y"),
                           ("frontmatter", "---\nstatus: done"), ("heading", "## Other"),
                           ("setext", "Title\n==="), ("fence", "```\nx\n```"),
                           ("obsidian", "- a %" + "% b"), ("html", "<div hidden>x</div>")):
            with self.subTest(name=name):
                rel = self.proposal("acme-" + name, [dict(APPEND, text=text)])
                code, data = self.run_json("--proposal", rel)
                result = data["results"][0]
                self.assertEqual(result["status"], "invalid", name)
                self.assertIn({"rule": "append-text", "op": 0}, result["findings"])
                self.assertNotIn(text.encode(), self.read(PROJECT))

    def test_setext_heading_or_open_fence_in_target_refuses(self):
        text = self.read(PROJECT).decode()
        for name, extra, rule in (("setext", "\nNext steps\n---\n", "setext-heading"),
                                  ("fence", "\n```\nopen fence\n", "target-markup")):
            with self.subTest(name=name):
                self.write(PROJECT, text + extra)
                rel = self.proposal("acme-" + name, [APPEND])
                code, data = self.run_json("--proposal", rel)
                self.assertEqual(data["results"][0]["findings"], [{"rule": rule, "op": 0}])
        self.write(PROJECT, text)

    def test_heading_variants_match_like_a_renderer(self):
        text = self.read(PROJECT).decode()
        self.write(PROJECT, text.replace("## Completed and verified",
                                         "##   Completed and verified  ##"))
        self.proposal("acme-variant", [APPEND])
        code, data = self.run_json()
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))

    def test_status_lines_in_appends_and_creates_are_held(self):
        rel = self.proposal("acme-status", [dict(APPEND, text="- status: done")])
        code, data = self.run_json("--proposal", rel)
        self.assertEqual(data["results"][0]["status"], "held")
        self.assertIn({"rule": "hold-status-change", "op": 0}, data["results"][0]["findings"])
        note = NOTE.replace("category: projects\n", "category: projects\nstatus: active\n")
        rel = self.proposal("acme-create", [dict(CREATE, content=note)], events=(EID2,))
        code, data = self.run_json("--proposal", rel)
        self.assertIn({"rule": "hold-status-change", "op": 0}, data["results"][0]["findings"])


# --------------------------------------------------------------------------
# Codex 3 / Gemini 9: approval names one file and the bytes that were held
# --------------------------------------------------------------------------

class ApprovalTests(FixVault):
    def held(self, pid, date="2026-01-16", new_text="Alex sets the launch date."):
        rel = self.proposal(pid, [dict(REPLACE, new_text=new_text)], mode="review_hold")
        if date != "2026-01-16":
            moved = rel.replace("2026-01-16", date)
            os.rename(self.path(rel), self.path(moved))
            rel = moved
        return rel

    def test_ambiguous_or_changed_approval_is_refused(self):
        second = self.held("acme-resume", date="2026-01-17", new_text="Sam sets the date.")
        first = self.held("acme-resume")
        code, data = self.run_json()
        self.assertEqual(sorted(r["status"] for r in data["results"]), ["held", "held"])
        approve = ["--approve", "acme-resume", "--approved-by", "alex"]
        self.assertEqual(self.publish(*approve)[0], 2)  # no --proposal: ambiguous
        self.assertEqual(self.publish("--proposal", first, "--proposal", second, *approve)[0], 2)
        Path(self.path(second)).write_text(self.read(second).decode().replace(
            "Sam sets the date.", "Sam sets another date."), encoding="utf-8")
        before = self.read(PROJECT)
        code, _, err = self.publish("--proposal", second, *approve)
        self.assertEqual(code, 2)
        self.assertIn("changed since it was held", err)
        self.assertEqual(self.read(PROJECT), before)
        code, data = self.run_json("--proposal", second)  # re-held: a new hold receipt
        self.assertEqual(data["results"][0]["status"], "held")
        code, data = self.run_json("--proposal", second, *approve)
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))
        self.assertIn("Sam sets another date.", self.read(PROJECT).decode())
        self.assertNotIn("Alex sets the launch date.", self.read(PROJECT).decode())

    def test_pending_cannot_be_approved_and_held_waits_for_a_human(self):
        rel = self.proposal("acme-state", [{"op": "append_under_heading",
                                            "path": "Current State.md",
                                            "heading": "## Recently closed",
                                            "text": "- 2026-01-16: Templates."}])
        approve = ["--proposal", rel, "--approve", "acme-state", "--approved-by", "alex"]
        self.assertEqual(self.publish(*approve)[0], 2)  # still pending
        self.assertEqual(self.run_json()[1]["results"][0]["status"], "held")
        config = Path(self.path("_meta/publisher-config.json"))
        data = json.loads(config.read_text(encoding="utf-8"))
        data["approval"]["review_hold_conditions"].remove("current_state_rewrite")
        config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        before = self.read("Current State.md")
        code, data = self.run_json()
        self.assertEqual((code, data["results"]), (0, []))  # still held, unchanged
        self.assertEqual(self.read("Current State.md"), before)
        code, data = self.run_json(*approve)
        self.assertEqual(data["results"][0]["status"], "applied")


# --------------------------------------------------------------------------
# Codex 4: hard links
# --------------------------------------------------------------------------

class HardLinkTests(FixVault):
    def test_hard_linked_ledger_is_refused(self):
        outside = os.path.join(self.base, "outside.jsonl")
        Path(outside).write_bytes(b"")
        os.link(outside, self.path(bp.LEDGER))
        self.proposal("acme-one", [APPEND])
        code, out, _ = self.publish()
        self.assertEqual(code, 2)
        self.assertIn("[ledger-invalid]", out)
        self.assertEqual(os.path.getsize(outside), 0)

    def test_new_ledger_link_is_refused_at_append(self):
        self.proposal("acme-one", [APPEND])
        real = bp.load_ledger

        def link_after_load(root):
            records = real(root)
            Path(self.path(bp.LEDGER)).write_bytes(b"")
            os.link(self.path(bp.LEDGER), os.path.join(self.base, "outside.jsonl"))
            return records

        with mock.patch.object(bp, "load_ledger", link_after_load):
            code, data = self.run_json()
        self.assertEqual(code, 2)
        self.assertEqual([f["rule"] for f in data["findings"]], ["ledger-write-failed"])
        self.assertEqual(os.path.getsize(os.path.join(self.base, "outside.jsonl")), 0)

    def test_hard_linked_target_is_refused(self):
        outside = os.path.join(self.base, "outside.md")
        os.link(self.path(PROJECT), outside)
        before = Path(outside).read_bytes()
        self.proposal("acme-one", [APPEND])
        code, data = self.run_json()
        self.assertEqual(data["results"][0]["findings"], [{"rule": "hard-link", "op": None}])
        self.assertEqual(Path(outside).read_bytes(), before)


# --------------------------------------------------------------------------
# Codex 5 / Gemini 1: journal before mutation; Codex 9: rollback conflicts
# --------------------------------------------------------------------------

class RollbackTests(FixVault):
    def test_folder_sync_failure_at_any_write_rolls_everything_back(self):
        for n in range(1, 5):
            with self.subTest(failing_sync=n):
                rel = self.proposal(f"acme-sync-{n}", [dict(CREATE, path=f"projects/n{n}.md"),
                                                       APPEND])
                before = snap(self.vault)
                calls = []
                real = bp._sync_dir

                def flaky(fd, n=n, calls=calls, real=real):
                    calls.append(fd)
                    if len(calls) == n:
                        raise OSError(errno.EIO, "injected")
                    real(fd)

                with mock.patch.object(bp, "_sync_dir", flaky):
                    code, data = self.run_json("--proposal", rel)
                self.assertEqual(data["results"][0]["findings"],
                                 [{"rule": "write-failed", "op": None}])
                self.assert_untouched(before, [rel])
                self.assert_valid()

    def test_interrupt_after_the_status_line_rolls_back_too(self):
        rel = self.proposal("acme-launch", [CREATE, APPEND])
        before = snap(self.vault)
        real = bp.Journal.verify

        def interrupt(journal):
            real(journal)
            raise KeyboardInterrupt

        with mock.patch.object(bp.Journal, "verify", interrupt):
            code, _, err = self.publish()
        self.assertEqual(code, 130)
        self.assertIn("check the ledger", err)
        self.assertEqual(snap(self.vault), before)
        self.assertEqual(self.status_of(rel), "status: pending")

    def test_concurrent_edit_is_kept_and_reported_on_rollback(self):
        rel = self.proposal("acme-launch", [CREATE, APPEND])
        original = self.read(PROJECT)
        real = bp.Publisher.audit
        calls = []

        def audit(publisher):
            calls.append(1)
            found = real(publisher)
            if len(calls) == 2:
                with open(self.path(PROJECT), "a", encoding="utf-8") as f:
                    f.write("- Edited by Sam meanwhile.\n")
                found[(PROJECT, "broken-link", "injected")] += 1
            return found

        with mock.patch.object(bp.Publisher, "audit", audit):
            code, data = self.run_json()
        self.assertEqual(code, 2)
        # Slice 4 fix round: the original bytes the rollback could not put back are kept
        # in a new _meta/rollback-<random>.orig file (rollback-saved).
        found = [(f["path"], f["rule"]) for f in data["findings"]]
        self.assertEqual(found[0], (PROJECT, "rollback-conflict"))
        self.assertEqual([rule for _, rule in found[1:]], ["rollback-saved"])
        self.assertEqual(self.read(found[1][0]), original)
        self.assertIn(b"Edited by Sam meanwhile.", self.read(PROJECT))
        self.assertFalse(os.path.exists(self.path("projects/acme-launch.md")))
        self.assertEqual(self.status_of(rel), "status: pending")


# --------------------------------------------------------------------------
# Codex 6: staging substitution, both writers
# --------------------------------------------------------------------------

class StagingTests(FixVault):
    def test_publisher_staged_file_swapped_before_link(self):
        rel = self.proposal("acme-launch", [CREATE])
        real = os.link

        def swap_then_link(src, dst, **kw):
            os.unlink(src, dir_fd=kw["src_dir_fd"])
            fd = os.open(src, os.O_WRONLY | os.O_CREAT, 0o644, dir_fd=kw["src_dir_fd"])
            os.write(fd, b"foreign\n")
            os.close(fd)
            return real(src, dst, **kw)

        with mock.patch.object(bp.os, "link", swap_then_link):
            code, data = self.run_json()
        # Slice 4 (R7): the foreign file the link put at the new name is removed again
        # at once, so the rollback is clean and the proposal is marked rejected.
        self.assertEqual(code, 1)
        self.assertEqual(data["results"][0]["status"], "apply_failed")
        self.assertEqual(data["findings"], [])
        self.assertFalse(os.path.exists(self.path(CREATE["path"])))
        self.assertEqual(self.status_of(rel), "status: rejected")

    def test_publisher_staged_bytes_changed_before_rename(self):
        rel = self.proposal("acme-one", [APPEND])
        original = self.read(PROJECT)
        real = os.rename
        calls = []

        def tamper_then_rename(src, dst, **kw):
            if not calls:  # only the first rename: the publisher's own restore is real
                fd = os.open(src, os.O_WRONLY | os.O_APPEND, dir_fd=kw["src_dir_fd"])
                os.write(fd, b"tampered\n")
                os.close(fd)
            calls.append(dst)
            return real(src, dst, **kw)

        with mock.patch.object(bp.os, "rename", tamper_then_rename):
            code, data = self.run_json()
        # Slice 4 (R7): the tampered file is replaced by the original bytes at once.
        self.assertEqual(code, 1)
        self.assertEqual(data["results"][0]["findings"],
                         [{"rule": "staging-changed", "op": None}])
        self.assertEqual(self.read(PROJECT), original)
        self.assertEqual(self.status_of(rel), "status: rejected")


@unittest.skipUnless(POSIX and bv.DIR_FD_WALK, "needs dir_fd")
class IntakeWriterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vault = os.path.join(os.path.realpath(tmp.name), "vault")
        shutil.copytree(Path(__file__).resolve().parent.parent / "vault-template", self.vault)
        self.args = ["--vault", self.vault, "--agent", "coder", "--scope", "projects/acme",
                     "--source", "Launch checklist", "--date", "2026-01-15",
                     "--event-id", EID, "--format", "json"]

    def run_cli(self):
        code, out, err = quiet(bni.main, self.args)
        self.assertNotIn("Traceback", out + err)
        return code, (json.loads(out) if out.strip().startswith("{") else None), err

    def notes(self):
        return sorted(n for n in os.listdir(os.path.join(self.vault, "intake"))
                      if n.endswith("-coder.md") or n.startswith(".tmp-"))

    def test_swapped_or_changed_staging_is_not_published(self):
        real = os.link
        for name in ("swap", "tamper"):
            with self.subTest(name=name):
                def link(src, dst, name=name, **kw):
                    d = kw["src_dir_fd"]
                    if name == "swap":
                        os.unlink(src, dir_fd=d)
                        fd = os.open(src, os.O_WRONLY | os.O_CREAT, 0o644, dir_fd=d)
                    else:
                        fd = os.open(src, os.O_WRONLY | os.O_APPEND, dir_fd=d)
                    os.write(fd, b"foreign\n")
                    os.close(fd)
                    return real(src, dst, **kw)

                with mock.patch.object(bni.os, "link", link):
                    code, data, _ = self.run_cli()
                self.assertEqual(code, 1)
                self.assertEqual(data["status"], "refused")
                self.assertEqual([n for n in self.notes() if not n.startswith(".tmp-")], [])
                for leftover in self.notes():
                    os.unlink(os.path.join(self.vault, "intake", leftover))

    def test_cleanup_failure_is_reported(self):
        real = os.unlink

        def unlink(path, *a, **kw):
            if str(path).startswith(".tmp-"):
                raise OSError(errno.EIO, "injected")
            return real(path, *a, **kw)

        with mock.patch.object(bni.os, "unlink", unlink):
            code, data, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual([f["rule"] for f in data["findings"]], ["cleanup-failed"])

    def test_identical_retry_syncs_again_and_interrupt_message(self):
        real = bni.Intake.sync
        with mock.patch.object(bni.Intake, "sync", side_effect=OSError(errno.EIO, "x")):
            self.assertEqual(self.run_cli()[0], 1)
        calls = []
        with mock.patch.object(bni.Intake, "sync", lambda s: calls.append(1) or real(s)):
            code, data, _ = self.run_cli()
        self.assertEqual((code, data["status"], calls), (0, "identical", [1]))
        os.unlink(os.path.join(self.vault, "intake", self.notes()[0]))
        with mock.patch.object(bni.Intake, "sync", side_effect=KeyboardInterrupt):
            code, _, err = self.run_cli()
        self.assertEqual(code, 130)
        self.assertIn("after the note was linked", err)


# --------------------------------------------------------------------------
# Codex 7: stale writes, proposal revisions; Codex 8: re-checks inside the lock
# --------------------------------------------------------------------------

class RecheckTests(FixVault):
    def test_edit_right_before_the_rename_is_stale(self):
        self.proposal("acme-one", [APPEND])
        real = bp.Dirs.verify
        done = []

        def edit_then_verify(dirs, parts):
            if parts == ("projects",) and not done:
                done.append(1)
                with open(self.path(PROJECT), "a", encoding="utf-8") as f:
                    f.write("- Edited by Sam.\n")
            return real(dirs, parts)

        with mock.patch.object(bp.Dirs, "verify", edit_then_verify):
            code, data = self.run_json()
        self.assertEqual(data["results"][0]["findings"], [{"rule": "target-changed", "op": None}])
        self.assertIn(b"Edited by Sam.", self.read(PROJECT))
        self.assertNotIn(APPEND["text"].encode(), self.read(PROJECT))

    def test_changed_proposal_is_never_overwritten(self):
        rel = self.proposal("acme-one", [dict(APPEND, expected_sha256="d" * 64)])
        real = bp.Publisher.process

        def change_after(publisher, item):
            result = real(publisher, item)
            with open(self.path(rel), "a", encoding="utf-8") as f:
                f.write("\nRevised by the curator.\n")
            return result

        with mock.patch.object(bp.Publisher, "process", change_after):
            code, data = self.run_json()
        self.assertIn({"rule": "status-not-updated", "op": None},
                      [{"rule": r, "op": None} for r in self.ledger()[-1]["rules"]])
        self.assertIn(b"Revised by the curator.", self.read(rel))
        self.assertEqual(self.status_of(rel), "status: pending")

    def test_source_or_config_change_before_writing_is_caught(self):
        for name in ("source", "config"):
            with self.subTest(name=name):
                rel = self.proposal("acme-" + name, [APPEND])
                real = bp.Publisher.audit
                calls = []

                def audit(publisher, name=name, calls=calls, real=real):
                    if not calls:
                        if name == "source":
                            with open(self.path("intake/" + INTAKE_NAME), "a",
                                      encoding="utf-8") as f:
                                f.write("\n- One more claim. (reported_claim, chat)\n")
                        else:
                            config = Path(self.path("_meta/publisher-config.json"))
                            data = json.loads(config.read_text(encoding="utf-8"))
                            data["deny"].append(PROJECT)
                            config.write_text(json.dumps(data), encoding="utf-8")
                    calls.append(1)
                    return real(publisher)

                before = self.read(PROJECT)
                with mock.patch.object(bp.Publisher, "audit", audit):
                    code, data = self.run_json("--proposal", rel)
                result = data["results"][0]
                self.assertEqual(self.read(PROJECT), before)
                if name == "source":
                    self.assertEqual(result["status"], "stale_hash")
                else:
                    self.assertEqual(result["status"], "invalid")
                    self.assertIn("op-denied", [f["rule"] for f in result["findings"]])

    def test_source_without_matching_event_id_is_invalid(self):
        self.write("intake/" + INTAKE_NAME, "just text, no frontmatter\n")
        self.proposal("acme-one", [APPEND])
        code, data = self.run_json()
        self.assertEqual(data["results"][0]["status"], "invalid")
        self.assertIn({"rule": "source-event-mismatch", "op": None},
                      data["results"][0]["findings"])

    def test_findings_on_targets_fail_even_if_old(self):
        text = self.read(PROJECT).decode()
        self.write(PROJECT, text + "\nSee [[projects/nowhere]].\n")
        self.proposal("acme-one", [APPEND])
        code, data = self.run_json()
        self.assertEqual(data["results"][0]["status"], "audit_failed")
        self.assertNotIn(APPEND["text"].encode(), self.read(PROJECT))


# --------------------------------------------------------------------------
# Codex 10: ledger I/O
# --------------------------------------------------------------------------

class LedgerIOTests(FixVault):
    def test_short_writes_still_give_whole_lines(self):
        self.proposal("acme-one", [APPEND])
        real = os.write
        with mock.patch.object(bp.os, "write", lambda fd, data: real(fd, bytes(data[:8]))):
            self.assertEqual(self.publish()[0], 0)
        self.assertEqual([r["status"] for r in self.ledger()], ["applied"])

    def test_failed_append_is_reported_and_leaves_no_partial_line(self):
        rel = self.proposal("acme-one", [APPEND])
        real = bp._write_all

        def full(fd, data):
            if bytes(data[:2]) == b'{"':
                real(fd, data[:5])
                raise OSError(errno.ENOSPC, "injected")
            real(fd, data)

        with mock.patch.object(bp, "_write_all", full):
            code, data = self.run_json()
        self.assertEqual((code, data["ok"]), (2, False))
        self.assertEqual([f["rule"] for f in data["findings"]], ["ledger-write-failed"])
        self.assertEqual(self.read(bp.LEDGER), b"")
        self.assertEqual(self.status_of(rel), "status: applied")
        self.proposal("acme-two", [dict(APPEND, text="- again")])  # same event
        code, data = self.run_json()
        # Slice 4 (R4): only the ledger says "applied"; the unrecorded applied file holds
        # the other proposal for a human instead.
        self.assertEqual((data["results"][0]["status"], data["results"][0]["findings"]),
                         ("held", [{"rule": "hold-unrecorded-applied", "op": None}]))

    def test_incomplete_or_mistyped_records_refuse(self):
        event = {"event_id": EID, "intake_path": "intake/" + INTAKE_NAME,
                 "source_sha256": "0" * 64}
        good = {"ts": "2026-01-16T08:00:00Z", "proposal_id": "first", "proposal_path": None,
                "proposal_sha256": "1" * 64, "status": "applied", "ops": 1, "rules": [],
                "events": [event]}
        for bad in ({"ts": "bad", "status": "applied", "events": [], "proposal_id": "first"},
                    dict(good, ts="bad"), dict(good, proposal_id=["first"]),
                    dict(good, ops=True), dict(good, rules=[1]), dict(good, extra=1),
                    dict(good, proposal_path="../x.md"), dict(good, events=[{"x": 1}])):
            with self.subTest(bad=bad):
                self.write(bp.LEDGER, json.dumps(bad) + "\n")
                code, out, _ = self.publish()
                self.assertEqual(code, 2)
                self.assertIn("[ledger-invalid]", out)
        self.write(bp.LEDGER, json.dumps(good) + "\n")
        self.assertEqual(self.publish()[0], 0)


# --------------------------------------------------------------------------
# Codex 11, 12, 17, 20: Markdown and privacy engine
# --------------------------------------------------------------------------

FIX = Path(__file__).parent / "fixtures" / "proposals"


class MarkdownTests(unittest.TestCase):
    def setUp(self):
        self.name = "2026-01-15-acme-website-status.md"
        self.valid = (FIX / self.name).read_text(encoding="utf-8")
        self.assertEqual(self.rules_of(self.valid), set())

    def rules_of(self, text):
        return {f.rule for f in bv.validate_proposal_file(
            "intake/proposals/" + self.name, text, bv.load_schema("proposal"))}

    def test_heading_variants(self):
        table = ("\n| claim | verification | source | learned_on | true_as_of | quote |"
                 " disposition |\n| --- | --- | --- | --- | --- | --- | --- |\n"
                 "| x | contradiction | y | 2026-01-15 | 2026-01-15 | \"q\" | hold |\n")
        for heading in (" ## Claims & Provenance", "   ## Claims & Provenance",
                        "##\tClaims & Provenance", "## Claims & Provenance ##"):
            with self.subTest(heading=heading):
                self.assertIn("duplicate-section",
                              self.rules_of(self.valid + "\n" + heading + "\n" + table))
        self.assertEqual(bv.atx_heading("## Operations#"), (2, "Operations#"))
        self.assertEqual(bv.atx_heading("## #"), (2, ""))
        self.assertIn("setext-heading", self.rules_of(self.valid + "\nOperations\n---\n"))
        self.assertIn("ambiguous-heading", self.rules_of(self.valid + "\n> ## Operations\n"))

    def test_masking_fails_closed(self):
        for line, rule in (("[Acme](url`) <div hidden> `", "html-block"),
                           ("[Acme](url`) %" + "% hidden `", "obsidian-comment"),
                           ("| `a | <div hidden> | b` |", "html-block")):
            with self.subTest(line=line):
                self.assertIn(rule, {f.rule for f in bv._html_findings("x", line, 1, "error")})
        self.assertEqual(bv._html_findings("x", "Use `<div>` here.", 1, "error"), [])

    def test_container_code_in_operations(self):
        for extra in ('-     {"operations": []}', '>     {"operations": []}',
                      '-\n      {"operations": []}', '- ## Sub\n      {"operations": []}',
                      '1.     {"operations": []}'):
            with self.subTest(extra=extra):
                text = self.valid.replace("## Operations\n", "## Operations\n\n" + extra + "\n\n")
                self.assertIn("operations-block", self.rules_of(text))

    def test_punctuation_leading_email_autolinks(self):
        for local in ("+x", ".x", "_x", "x"):
            with self.subTest(local=local):
                self.assertEqual(bv.scan_privacy("<" + local + AT + "host>"),
                                 [(1, "email-address")])


# --------------------------------------------------------------------------
# Codex 13 / Gemini 2: nothing private reaches output, ledger, receipts or indexes
# --------------------------------------------------------------------------

class PrivacyTests(FixVault):
    def test_private_names_are_redacted_everywhere(self):
        rel = self.proposal("acme-one", [APPEND])
        private = rel.replace("acme-one", PRIVATE_SLUG)
        os.rename(self.path(rel), self.path(private))
        intake = INTAKE_NAME.replace("-coder.md", "-" + PRIVATE_AGENT + ".md")
        text = self.read(private).decode().replace(INTAKE_NAME, intake)
        self.write(private, text)
        code, out, err = self.publish()
        code, data = self.run_json()
        for blob in (out + err, json.dumps(data), self.read(bp.LEDGER).decode(),
                     self.read(bp.RECEIPTS).decode()):
            self.assertNotIn(PRIVATE_SLUG, blob)
            self.assertNotIn(PRIVATE_AGENT, blob)
        self.assertIn(bp.REDACTED, out)
        self.assertNotIn("privacy-", " ".join(f.rule for f in bv.validate_vault(self.vault)
                                              if f.path == bp.RECEIPTS))

    def test_escaped_private_title_never_reaches_an_index(self):
        note = NOTE.replace("title: Acme launch plan",
                            'title: "Plan for sam.ops\\u0040acme-mail.example"')
        self.proposal("acme-launch", [dict(CREATE, content=note)])
        code, data = self.run_json()
        self.assertEqual(data["results"][0]["status"], "invalid")
        self.assertEqual(data["results"][0]["findings"],
                         [{"rule": "privacy-email-address", "op": 0}])
        self.assertNotIn(b"acme-mail", self.read("_index/projects.md"))


# --------------------------------------------------------------------------
# P2s and P3s: statuses, case, listings, receipts, malformed values, dedupe, ids
# --------------------------------------------------------------------------

class P2Tests(FixVault):
    def test_bom_and_status_comment_apply_in_dry_run_and_real_run(self):
        for name, edit in (("bom", lambda t: "\ufeff" + t),
                           ("comment", lambda t: t.replace("status: pending",
                                                           "status: pending # new"))):
            with self.subTest(name=name):
                rel = self.proposal("acme-" + name, [dict(APPEND, text="- " + name)],
                                    events=(EID if name == "bom" else EID2,))
                self.write(rel, edit(self.read(rel).decode()))
                self.assertEqual(self.run_json("--dry-run", "--proposal", rel)[1]["results"][0]
                                 ["status"], "applied")
                self.assertEqual(self.run_json("--proposal", rel)[1]["results"][0]["status"],
                                 "applied")
                self.assertIn("status: applied", self.read(rel).decode())
        self.assertIn("status: applied # new", self.read(rel).decode())

    def test_case_variant_category_is_invalid(self):
        self.proposal("acme-case", [dict(CREATE, path="Projects/acme-launch.md")])
        code, data = self.run_json()
        self.assertIn({"rule": "path-case", "op": 0}, data["results"][0]["findings"])

    def test_unlistable_category_fails_closed(self):
        rel = self.proposal("acme-launch", [CREATE])
        before = snap(self.vault)
        real = bv._list_dir

        def listing(root, parts):
            if parts == ("projects",) and inspect.stack()[1].function == "_md_files":
                raise OSError(errno.EIO, "injected")
            return real(root, parts)

        with mock.patch.object(bv, "_list_dir", listing):
            code, data = self.run_json()
        self.assertEqual(data["results"][0]["findings"],
                         [{"rule": "index-unreadable", "op": None}])
        self.assert_untouched(before, [rel])

    def test_receipts_problems_keep_json_and_receipts_stay_small(self):
        os.remove(self.path(bp.RECEIPTS))
        os.symlink(os.path.join(self.base, "elsewhere.md"), self.path(bp.RECEIPTS))
        self.proposal("acme-one", [APPEND])
        code, data = self.run_json()
        self.assertEqual(code, 2)
        self.assertEqual([f["rule"] for f in data["findings"]], ["receipts-failed"])
        self.assertEqual(data["results"][0]["status"], "applied")
        record = self.ledger()[0]
        many = [dict(record, events=[dict(record["events"][0], event_id=f"{n:08x}" + EID[8:])])
                for n in range(3000)]
        small = bp.render_receipts(many, limit=64 * 1024)
        self.assertLessEqual(len(small), 64 * 1024)
        self.assertIn(b"older rows are left out", small)

    def test_malformed_values_are_invalid_not_internal_errors(self):
        rel = self.proposal("acme-one", [APPEND])
        text = self.read(rel).decode()
        for name, edit in (("id-list", lambda t: t.replace("proposal_id: acme-one",
                                                           "proposal_id: [acme-one]")),
                           ("events-int", lambda t: re.sub(r"source_events:\n(?:  .*\n)+",
                                                           "source_events: 123\n", t)),
                           ("no-status", lambda t: t.replace("status: pending\n", "")),
                           ("odd-status", lambda t: t.replace("status: pending", "status: odd")),
                           ("surrogate", lambda t: t.replace("Launch checklist signed off",
                                                             "Launch \\ud800 signed off"))):
            with self.subTest(name=name):
                self.write(rel, edit(text))
                code, out, err = self.publish("--json")
                self.assertNotIn("internal error", err)
                data = json.loads(out)
                self.assertEqual(data["results"][0]["status"], "invalid", name)

    def test_changed_resubmission_is_recorded_again(self):
        self.proposal("acme-one", [dict(APPEND, expected_sha256="d" * 64)])
        self.publish()
        self.proposal("acme-one", [dict(APPEND, expected_sha256="e" * 64)], events=(EID2,))
        self.publish()
        self.assertEqual([r["status"] for r in self.ledger()], ["stale_hash", "stale_hash"])
        self.assertEqual([r["events"][0]["event_id"] for r in self.ledger()], [EID, EID2])

    def test_long_ids_keep_duplicate_protection(self):
        pid = "acme-" + "x" * 196
        self.proposal(pid, [APPEND])
        self.assertEqual(self.publish()[0], 0)
        self.assertEqual(self.ledger()[0]["proposal_id"], pid)
        applied = self.read(f"intake/proposals/2026-01-16-{pid}.md")  # kept: the record's file
        rel = self.proposal(pid, [dict(APPEND, text="- again")], events=(EID2,))
        os.rename(self.path(rel), self.path(rel.replace("2026-01-16", "2026-01-17")))
        self.write(rel, applied.decode())
        code, data = self.run_json()
        self.assertEqual(data["results"][0]["findings"],
                         [{"rule": "proposal-applied", "op": None}])

    def test_overlapping_old_text_counts_twice(self):
        op = {"op": "replace_once", "old_text": "--", "new_text": "++"}
        with self.assertRaises(bp.Outcome):
            bp.apply_text_op("---", op, 0)


# --------------------------------------------------------------------------
# Lint: Gemini 6, 7; Codex 13, 19
# --------------------------------------------------------------------------

class LintTests(unittest.TestCase):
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
        self.root.mkdir()
        (self.root / "README.md").write_text("# Acme\n", encoding="utf-8")

    def lint(self, *args):
        code, out, err = quiet(blp.main, ["--root", str(self.root), "--json", *args])
        self.assertNotIn("Traceback", out + err)
        return code, json.loads(out) if out else None, out + err

    def git(self, *args):
        if GIT is None:
            self.skipTest("git is not installed")
        subprocess.run(["git", *args], cwd=self.root, capture_output=True, check=True)

    def test_private_or_denied_file_names_are_flagged_and_never_printed(self):
        term = "Zqx" + "corpwidget"
        (self.root / blp.DENY_FILE).write_text(term + "\n", encoding="utf-8")
        (self.root / ("notes-" + term.lower() + ".md")).write_text("clean\n", encoding="utf-8")
        (self.root / (EMAIL + ".md")).write_text("clean\n", encoding="utf-8")
        code, data, text = self.lint()
        self.assertEqual(code, 1)
        self.assertEqual(sorted(f["rule"] for f in data["findings"]),
                         ["deny-term", "privacy-email-address"])
        self.assertTrue(all(f["path"].startswith("(redacted:") for f in data["findings"]))
        self.assertNotIn(term.lower(), text)
        self.assertNotIn(EMAIL, text)

    def test_deny_file_through_a_symlinked_folder_is_still_tracked(self):
        self.git("init", "-q")
        (self.root / ".gitignore").write_text(blp.DENY_FILE + "\n", encoding="utf-8")
        (self.root / "sub").mkdir()
        (self.root / "sub" / "deny.txt").write_text("term\n", encoding="utf-8")
        self.git("add", "-f", "sub/deny.txt")
        os.symlink(self.root / "sub", self.base / "alias")
        code, data, _ = self.lint("--deny-file", str(self.base / "alias" / "deny.txt"))
        self.assertEqual(code, 2)
        self.assertEqual([e["rule"] for e in data["errors"]], ["deny-file-tracked"])

    def test_staged_uses_the_staged_allow_list(self):
        self.git("init", "-q")
        (self.root / ".gitignore").write_text(blp.DENY_FILE + "\n", encoding="utf-8")
        (self.root / "notes.md").write_text(EMAIL + "\n", encoding="utf-8")
        self.git("add", "-A")
        (self.root / blp.ALLOW_FILE).write_text(
            "notes.md privacy-email-address 1  # unstaged, must not count\n", encoding="utf-8")
        code, data, _ = self.lint("--staged")
        self.assertEqual(code, 1)
        self.git("add", blp.ALLOW_FILE)
        self.assertEqual(self.lint("--staged")[0], 0)

    @unittest.skipUnless(POSIX, "needs os.walk error injection on POSIX")
    def test_walk_errors_fail_closed(self):
        (self.root / "docs").mkdir()
        (self.root / "docs" / "a.md").write_text(EMAIL + "\n", encoding="utf-8")
        real = os.scandir

        def scandir(path="."):
            if str(path).endswith("docs"):
                raise OSError(errno.EIO, "injected", str(path))
            return real(path)

        with mock.patch.object(os, "scandir", scandir):
            code, data, _ = self.lint()
        self.assertEqual(code, 2)
        self.assertEqual([(e["path"], e["rule"]) for e in data["errors"]],
                         [("docs", "walk-failed")])


if __name__ == "__main__":
    unittest.main()
