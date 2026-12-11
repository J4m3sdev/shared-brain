"""The second targeted fix round for the re-audits of the consolidated fix round
(Codex 1 to 15, Gemini 1 to 6). One named regression test (or more) per item; each fails
on the code before this round. Fake data only; private-looking values are built at
runtime."""

import errno
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _util  # noqa: F401
import brain_lint_privacy as blp
import brain_new_intake as bni
import brain_publish as bp
import brain_validate as bv
import test_slice4_docs_sync as docs_sync
import test_slice4_fix_round as fix_round
import test_slice4_part_a as part_a
from test_publish import APPEND, EID, EID2, INTAKE_NAME, PROJECT, ROOT
from test_slice3_fix_round import POSIX, quiet
from test_slice4_fix_round import KEY, MAC, NESTED, _saved
from test_slice4_part_a import CLAIMS_TABLE, EMAIL, S4Vault, proposal_rules, valid_proposal

B = "`"
HOME_NAME = "acme" + "user"  # an account name that is not a placeholder


def load_tests(loader, tests, pattern):
    """Only the tests defined in this module: the classes below reuse fixtures (and so
    inherit the tests) of other modules, whose tests run there."""
    def flat(suite):
        for test in suite:
            yield from flat(test) if isinstance(test, unittest.TestSuite) else [test]
    return unittest.TestSuite(t for t in flat(tests)
                              if t._testMethodName in type(t).__dict__)


def _ledger(vault):
    path = Path(vault, *bp.LEDGER.split("/"))
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()]


def _write_ledger(vault, records):
    Path(vault, *bp.LEDGER.split("/")).write_text(
        "".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in records),
        encoding="utf-8")


# --------------------------------------------------------------------------
# Item 1 (Codex P0 1): the held/rejected status write keeps the original recoverable
# --------------------------------------------------------------------------

class StatusWriteTests(S4Vault):
    def test_item1_swapped_status_write_keeps_the_original_and_exits_2(self):
        rel = self.proposal("acme-one", [APPEND], mode="review_hold")
        original = self.read(rel)
        real = os.rename
        calls = []

        def swap_then_rename(src, dst, **kw):
            if not calls:  # the staged status line is swapped for foreign bytes
                part_a._swap_tmp(kw["src_dir_fd"], src)
            calls.append(dst)
            return real(src, dst, **kw)

        with mock.patch.object(bp.os, "rename", swap_then_rename):
            code, data = self.run_json()
        self.assertEqual(code, 2)
        self.assertFalse(data["ok"])
        result = data["results"][0]
        self.assertIn({"rule": "status-not-updated", "op": None}, result["findings"])
        found, saved = _saved(data)
        self.assertIn((rel, "rollback-conflict"), found)
        self.assertEqual([self.read(path) for path in saved], [original])
        self.assertEqual(self.read(rel), b"foreign\n")  # left alone, and reported
        self.assertIn("status-not-updated", _ledger(self.vault)[-1]["rules"])


# --------------------------------------------------------------------------
# Item 2 (Gemini 1): validator findings are vault-relative, never (redacted) for a home
# --------------------------------------------------------------------------

class VaultRelativeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # .../_/Users/<name>/my-brain: the home-path pattern matches the vault path
        self.vault = os.path.join(os.path.realpath(tmp.name), "_", "Users", HOME_NAME,
                                  "my-brain")
        shutil.copytree(ROOT / "vault-template", self.vault)
        self.bad = "intake/2026-01-15-" + EID + "-coder.md"
        Path(self.vault, *self.bad.split("/")).write_text("not a note\n", encoding="utf-8")

    def test_item2_absolute_vault_under_a_home_shows_vault_relative_paths(self):
        self.assertTrue(bv.private_name(self.vault))
        for args in ([self.vault], [self.vault, "--format", "json"],
                     [os.path.join(self.vault, *self.bad.split("/"))]):
            with self.subTest(args=args):
                code, out, err = quiet(bv.main, args)
                self.assertEqual(code, 1)
                self.assertNotIn(HOME_NAME, out + err)
                self.assertNotIn(bv.REDACTED, out)
                if "json" in args:
                    paths = {f["path"] for f in json.loads(out)["findings"]}
                    self.assertEqual(paths, {self.bad})
                else:
                    self.assertIn(self.bad + ":", out)

    def test_item2_arguments_never_echo_a_home_folder(self):
        private = "/Users/" + HOME_NAME + "/my-brain"
        self.assertEqual(bv.shown_arg(private), ".../my-brain")
        self.assertEqual(bv.shown_arg("/Users/alex/my-brain"), "/Users/alex/my-brain")
        self.assertEqual(bv.shown_arg("/home/" + HOME_NAME + "/" + KEY), ".../" + bv.REDACTED)
        code, out, err = quiet(bv.main, [private + "-missing"])
        self.assertEqual(code, 2)
        self.assertNotIn(HOME_NAME, out + err)
        self.assertIn(".../my-brain-missing", err)
        code, out, err = quiet(bv.main, ["/Users/alex/nope-missing"])  # a placeholder
        self.assertIn("/Users/alex/nope-missing", err)


# --------------------------------------------------------------------------
# Item 3 (Codex 6, Gemini 5): messages and usage errors go through the redaction
# --------------------------------------------------------------------------

class MessagePrivacyTests(S4Vault):
    def test_item3_duplicate_event_message_never_names_a_private_file(self):
        for private in (MAC, KEY):
            with self.subTest(kind=private[:3]):
                other = "intake/2026-01-15-" + EID + "-" + private + ".md"
                self.write(other, self.intake)
                for fmt in ("text", "json"):
                    code, out, err = quiet(bv.main, [self.vault, "--format", fmt])
                    self.assertEqual(code, 1)
                    self.assertIn("duplicate-event-id", out)
                    self.assertNotIn(private, out + err)
                os.remove(self.path(other))

    def test_item3_single_file_usage_error_never_echoes_a_private_name(self):
        folder = os.path.join(self.base, "notes-" + KEY)
        os.mkdir(folder)
        path = os.path.join(folder, "x.md")
        Path(path).write_text("# x\n", encoding="utf-8")
        code, out, err = quiet(bv.main, [path])
        self.assertEqual(code, 2)
        self.assertNotIn(KEY, out + err)

    def test_item3_host_name_right_before_md_is_private(self):
        host = "acme" + "." + "internal"
        for value in ("intake/proposals/2026-01-16-" + host + ".md",
                      "projects/nas." + "tail1234" + ".ts" + ".net.md"):
            with self.subTest(value=value):
                self.assertTrue(bv.private_name(value))
                self.assertIn("private-hostname", bv.name_privacy_hits(value))
        self.assertFalse(bv.private_name(PROJECT))


# --------------------------------------------------------------------------
# Item 4 (Codex 7): hash-matched applied records must also be valid and per path
# --------------------------------------------------------------------------

class AppliedEvidenceTests(S4Vault):
    def apply_one(self):
        rel = self.proposal("acme-one", [APPEND])
        code, data = self.run_json()
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))
        return rel

    def test_item4_invalid_hash_matched_applied_file_is_no_duplicate_evidence(self):
        rel = self.apply_one()
        text = self.read(rel).decode("utf-8").replace("event_id: " + EID, "event_id: " + EID2)
        self.write(rel, text)
        records = _ledger(self.vault)
        records[-1]["events"][0]["event_id"] = EID2
        records[-1]["proposal_sha256"] = bp._sha256(text.encode("utf-8"))
        _write_ledger(self.vault, records)
        other = self.proposal("acme-two", [dict(APPEND, text="- 2026-01-16: Second.")],
                              events=(EID2,))
        code, data = self.run_json()
        by_path = {r["path"]: r for r in data["results"]}
        self.assertEqual(by_path[other]["status"], "held")
        self.assertIn({"rule": "hold-unrecorded-applied", "op": None},
                      by_path[other]["findings"])
        self.assertEqual(by_path[rel]["status"], "invalid")
        self.assertIn("source-event-mismatch", {f["rule"] for f in by_path[rel]["findings"]})
        self.assertEqual(code, 1)

    def test_item4_invalid_mode_in_a_hash_matched_file_blocks_nothing(self):
        rel = self.apply_one()
        text = self.read(rel).decode("utf-8").replace("mode: auto_apply", "mode: bogus")
        self.write(rel, text)
        records = _ledger(self.vault)
        records[-1]["proposal_sha256"] = bp._sha256(text.encode("utf-8"))
        _write_ledger(self.vault, records)
        self.proposal("acme-two", [dict(APPEND, text="- 2026-01-16: Second.")])
        code, data = self.run_json()
        statuses = {r["path"]: r["status"] for r in data["results"]}
        self.assertNotIn("skipped_duplicate", statuses.values())
        self.assertEqual(statuses[rel], "invalid")

    def test_item4_copied_applied_file_is_reported(self):
        rel = self.apply_one()
        copy = rel.replace("acme-one", "acme-copy")
        shutil.copyfile(self.path(rel), self.path(copy))
        code, data = self.run_json("--proposal", copy)
        self.assertEqual(code, 1)
        self.assertEqual([(r["path"], r["status"]) for r in data["results"]],
                         [(copy, "invalid")])
        self.assertIn("filename-mismatch", {f["rule"] for f in data["results"][0]["findings"]})

    def test_item4_receipt_never_shows_applied_for_a_held_event(self):
        self.apply_one()
        name2 = INTAKE_NAME.replace(EID, EID2)
        records = _ledger(self.vault)
        fake = dict(records[-1], proposal_sha256="0" * 64,
                    events=[{"event_id": EID2, "intake_path": "intake/" + name2,
                             "source_sha256": bp._sha256(self.read("intake/" + name2))}])
        _write_ledger(self.vault, records + [fake])
        other = self.proposal("acme-two", [dict(APPEND, text="- 2026-01-16: Second.")],
                              events=(EID2,))
        code, data = self.run_json()
        self.assertEqual({r["path"]: r["status"] for r in data["results"]}[other], "held")
        row = next(line for line in self.read(bp.RECEIPTS).decode().splitlines()
                   if line.startswith("| " + EID2 + " |"))
        self.assertIn("| held |", row)
        self.assertNotIn("| applied |", row)


# --------------------------------------------------------------------------
# Item 5 (Codex 8, Gemini 4): a redacted path still binds holds and applied records
# --------------------------------------------------------------------------

class RedactedBindingTests(S4Vault):
    def test_item5_changed_private_named_held_proposal_is_held_again(self):
        pid = "acme-" + MAC
        rel = self.proposal(pid, [APPEND], mode="review_hold")
        code, data = self.run_json()
        self.assertEqual((code, data["results"][0]["status"]), (0, "held"))
        record = _ledger(self.vault)[-1]
        self.assertEqual((record["proposal_path"], record["proposal_id"]), (None, None))
        self.assertNotIn(MAC, json.dumps(record))
        self.proposal(pid, [APPEND])  # status back to pending, mode auto_apply
        original = self.read(PROJECT)
        code, data = self.run_json()
        self.assertEqual(data["results"][0]["status"], "held")
        self.assertIn({"rule": "hold-after-hold", "op": None}, data["results"][0]["findings"])
        self.assertEqual(self.read(PROJECT), original)
        self.assertEqual(self.status_of(rel), "status: held")

    def test_item5_applied_private_named_proposal_stays_bound(self):
        self.proposal("acme-" + MAC, [APPEND])
        self.assertEqual(self.run_json()[1]["results"][0]["status"], "applied")
        code, data = self.run_json()
        self.assertEqual((code, data["results"]), (0, []))
        self.proposal("acme-two", [dict(APPEND, text="- 2026-01-16: Second.")])
        data = self.run_json()[1]
        self.assertEqual([(r["status"], r["findings"]) for r in data["results"]],
                         [("skipped_duplicate", [{"rule": "events-applied", "op": None}])])

    def test_item5_unchanged_private_named_held_proposal_is_not_repeated(self):
        self.proposal("acme-" + MAC, [APPEND], mode="review_hold")
        self.run_json()
        count = len(_ledger(self.vault))
        code, data = self.run_json()
        self.assertEqual((code, data["results"], len(_ledger(self.vault))), (0, [], count))


# --------------------------------------------------------------------------
# Item 6 (Codex 11, 12): the git guide's scripts
# --------------------------------------------------------------------------

class GitGuideTests(docs_sync.GitSyncTests):
    def assert_not_pushed(self, start, done, why):
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("brain-sync: refusing: " + why, done.stderr)
        self.assertEqual(self.remote_log(), start)

    def test_item6_agent_script_refuses_an_earlier_local_canonical_commit(self):
        start = self.remote_log()
        with open(self.b / PROJECT, "a", encoding="utf-8") as f:
            f.write("\nEdited on an agent machine.\n")
        self.git(self.b, "commit", "-q", "-am", "a commit an agent should never make")
        done = self.run_doc(docs_sync.AGENT, self.b, check=False)
        self.assert_not_pushed(start, done,
                               "a local commit changes something other than new intake notes")

    def test_item6_agent_script_checks_notes_committed_by_hand(self):
        start = self.remote_log()
        note = self.intake(self.b, docs_sync.EID_B, "coder")
        with open(self.b / note, "a", encoding="utf-8") as f:
            f.write("- Ask " + EMAIL + ". (reported_claim, chat)\n")
        self.git(self.b, "add", "--", note)
        self.git(self.b, "commit", "-q", "-m", "intake: new notes")
        done = self.run_doc(docs_sync.AGENT, self.b, check=False)
        self.assert_not_pushed(start, done, note + " does not pass the validator")
        self.assertNotIn(EMAIL, done.stdout + done.stderr)

    def test_item6_agent_script_refuses_a_note_the_lint_skips(self):
        start = self.remote_log()
        note = self.intake(self.b, docs_sync.EID_B, "coder")
        with open(self.b / note, "a", encoding="utf-8") as f:
            f.write("- Binary\x00tail. (reported_claim, chat)\n")
        done = self.run_doc(docs_sync.AGENT, self.b, check=False)
        self.assert_not_pushed(start, done, "the privacy lint did not pass")
        self.assertEqual(self.git(self.b, "log", "--format=%s").stdout.splitlines(),
                         ["Start the shared-brain vault"])

    def conflict(self):
        """An agent machine with a commit it should never have made, behind the remote."""
        note = self.intake(self.b, docs_sync.EID_B, "coder")
        with open(self.b / PROJECT, "a", encoding="utf-8") as f:
            f.write("\nEdited on an agent machine.\n")
        self.git(self.b, "add", "-A")
        self.git(self.b, "commit", "-q", "-m", "a commit an agent should never make")
        with open(self.a / PROJECT, "a", encoding="utf-8") as f:
            f.write("\nPublished on the publisher machine.\n")
        self.git(self.a, "commit", "-q", "-am", "publish: notes, proposals and receipts")
        self.git(self.a, "push", "-q")
        return note

    def assert_not_reset(self, done):
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.git(self.b, "log", "-1", "--format=%s").stdout.strip(),
                         "a commit an agent should never make")
        self.assertIn("Edited on an agent machine.", (self.b / PROJECT).read_text("utf-8"))

    def test_item6_recovery_never_resets_after_a_failed_backup(self):
        self.conflict()
        (self.b.parent / "brain-pending").write_text("in the way\n", encoding="utf-8")
        self.assert_not_reset(self.run_doc(docs_sync.RECOVER, self.b, check=False))

    def test_item6_recovery_never_resets_after_a_failed_fetch(self):
        self.conflict()
        moved = self.remote.with_name("remote-away.git")
        os.rename(self.remote, moved)
        try:
            self.assert_not_reset(self.run_doc(docs_sync.RECOVER, self.b, check=False))
        finally:
            os.rename(moved, self.remote)


# --------------------------------------------------------------------------
# Item 7 (Codex 13): a trailing slash never follows an explicit symlink
# --------------------------------------------------------------------------

@unittest.skipUnless(POSIX, "needs symlinks")
class LintTrailingSlashTests(unittest.TestCase):
    setUp = part_a.LintP2Tests.setUp
    lint = part_a.LintP2Tests.lint

    def test_item7_trailing_slash_on_a_symlinked_folder_is_still_the_link(self):
        link = str(self.root / ("team-" + EMAIL))
        os.symlink("sub", link)
        for arg in (link, link + "/", link + "/.", link + "//./"):
            with self.subTest(suffix=arg[len(link):]):
                code, data = self.lint(arg)
                self.assertEqual(code, 1)
                self.assertEqual([f["rule"] for f in data["findings"]],
                                 ["privacy-email-address"])
                self.assertEqual((data["scanned"], data["skipped"].get("symlink")), (0, 1))

    def test_item7_symlink_to_the_deny_list_is_still_name_scanned(self):
        os.symlink(blp.DENY_FILE, self.root / ("team-" + EMAIL))
        code, data = self.lint()
        self.assertEqual(code, 1)
        self.assertEqual([f["rule"] for f in data["findings"]], ["privacy-email-address"])


# --------------------------------------------------------------------------
# Item 8 (Codex 9, Gemini 2): anything but a plain inline link masks nothing after it
# --------------------------------------------------------------------------

HIDDEN = {
    "nested link, html": "- [a [b](c)](d" + B + ") " + B + "x <div hidden> " + B,
    "nested link, comment": "- [a [b](c)](d" + B + ") " + B + "x <!-- hello --> " + B,
    "nested link, obsidian": "- [a [b](c)](d" + B + ") " + B + "x %% " + B,
    "prose pipe": "- " + B + "a | b" + B + " <div hidden> " + B,
    "link first in link text": "- [[a](b)](c" + B + ") " + B + "x <!-- " + B,
    "autolink in link text": "- [<https://example.test>](c" + B + ") " + B
                             + "x <div hidden> " + B,
    "title without space": '- [x](<https://example.test>"b' + B + '") ' + B + "c <!-- " + B,
    "open paren in title": "- [x](a (b(c" + B + ")) " + B + "d %% " + B,
    "backtick in an autolink": "- <https://a.example.test/" + B + "x> <div hidden> " + B,
}


class LinkMaskTests(S4Vault):
    def test_item8_every_repro_is_found_and_plain_markup_still_passes(self):
        for name, text in HIDDEN.items():
            with self.subTest(name=name):
                self.assertNotEqual(bv._html_findings("x", text, 1, "error"), [])
                self.assertFalse(bp.append_text_safe(text))
        for text in ("- see [docs](https://example.test/a" + B + "b) and " + B + "<div>" + B,
                     "- [x](a (t)) and " + B + "<b>" + B, "- [x](a 't') and " + B + "%%" + B,
                     "| a | " + B + "<b>" + B + " | c |", "- <https://a.example.test> and "
                     + B + "<b>" + B, "- a | b and " + B + "<b>" + B):
            with self.subTest(text=text):
                self.assertEqual(bv._html_findings("x", text, 1, "error"), [])
                self.assertTrue(bp.append_text_safe(text))

    def test_item8_publisher_refuses_the_append(self):
        rel = self.proposal("acme-one", [dict(APPEND, text=HIDDEN["nested link, html"])])
        original = self.read(PROJECT)
        code, data = self.run_json()
        self.assertEqual((code, data["results"][0]["status"]), (1, "invalid"))
        self.assertEqual(self.read(PROJECT), original)
        self.assertEqual(self.status_of(rel), "status: rejected")


# --------------------------------------------------------------------------
# Item 9 (Codex 10, Gemini 3): a linked section title is refused
# --------------------------------------------------------------------------

LINKED = ("## [Claims & Provenance](a(b(c)))", "## [Claims & Provenance](a\\)b)",
          '## [Claims & Provenance](a "b)c")', '## [Claims & Provenance](guide "note )")',
          "## [Claims & Provenance](<guide)>)")


class LinkedHeadingTests(S4Vault):
    def test_item9_linked_claims_headings_are_refused(self):
        for heading in LINKED:
            with self.subTest(heading=heading):
                text = valid_proposal() + "\n" + heading + "\n" + CLAIMS_TABLE
                self.assertIn("ambiguous-heading", proposal_rules(text))
        self.assertEqual(proposal_rules(valid_proposal()), set())

    def test_item9_publisher_never_applies_one(self):
        rel = self.proposal("acme-one", [APPEND])
        with open(self.path(rel), "a", encoding="utf-8") as f:
            f.write("\n" + LINKED[0] + "\n" + CLAIMS_TABLE)
        original = self.read(PROJECT)
        code, data = self.run_json()
        self.assertEqual((code, data["results"][0]["status"]), (1, "invalid"))
        self.assertIn({"rule": "ambiguous-heading", "op": None}, data["results"][0]["findings"])
        self.assertEqual(self.read(PROJECT), original)


# --------------------------------------------------------------------------
# Item 10 (Codex 5): a created folder is registered before anything can fail
# --------------------------------------------------------------------------

class FolderRegistrationTests(S4Vault):
    made = property(lambda self: self.path("projects/launch"))

    def run_with(self, name, fail):
        """Run with os.<name> failing once (errno fail), the first call after the
        publisher made projects/launch."""
        self.proposal("acme-launch", [NESTED])
        real_mkdir, real = os.mkdir, getattr(os, name)
        state = {"made": False, "failed": False}

        def mkdir(path, *a, **kw):
            real_mkdir(path, *a, **kw)
            state["made"] = state["made"] or path == "launch"

        def failing(*a, **kw):
            if state["made"] and not state["failed"]:
                state["failed"] = True
                raise OSError(fail, "injected")
            return real(*a, **kw)

        with mock.patch.object(bp.os, "mkdir", mkdir), mock.patch.object(bp.os, name, failing):
            code, data = self.run_json()
        self.assertTrue(state["failed"])
        return code, data

    def assert_rolled_back_or_reported(self, code, data):
        if os.path.exists(self.made):
            self.assertEqual(code, 2)
            self.assertIn(("projects/launch", "rollback-conflict"),
                          [(f["path"], f["rule"]) for f in data["findings"]])
        else:
            self.assertEqual((code, data["findings"]), (1, []))

    def test_item10_stat_error_right_after_mkdir_is_never_silent(self):
        code, data = self.run_with("stat", errno.EIO)
        self.assertTrue(os.path.exists(self.made))  # its identity is unknown: left alone
        self.assert_rolled_back_or_reported(code, data)

    def test_item10_dup_error_after_mkdir_leaves_nothing_behind(self):
        code, data = self.run_with("dup", errno.EMFILE)
        self.assert_rolled_back_or_reported(code, data)
        self.assertFalse(os.path.exists(self.made))


# --------------------------------------------------------------------------
# Item 11: cleanup warning next to sync-failed (Codex 14, Gemini 6); vault wording
# --------------------------------------------------------------------------

class CleanupAndSyncTests(fix_round.IntakeTests):
    def test_item11_cleanup_warning_survives_a_sync_failure(self):
        with mock.patch.object(bni.Intake, "remove_own", return_value=False), \
                mock.patch.object(bni.Intake, "sync", side_effect=OSError(errno.EIO, "x")):
            code, data, _ = self.run_cli()
        self.assertEqual(code, 1)
        self.assertTrue(os.path.exists(self.final))
        self.assertEqual(sorted(f["rule"] for f in data["findings"]),
                         ["cleanup-failed", "sync-failed"])


class VaultWordingTests(unittest.TestCase):
    def test_item11_vault_instructions_require_the_tool_on_a_shared_vault(self):
        for rel in ("vault-template/AGENTS.md", "vault-template/intake/README.md"):
            text = " ".join((ROOT / rel).read_text(encoding="utf-8").split())
            with self.subTest(rel=rel):
                self.assertNotIn("Prefer the shared-brain", text)
                self.assertNotIn("Writing by hand works too", text)
                self.assertIn("always use", text)


if __name__ == "__main__":
    unittest.main()
