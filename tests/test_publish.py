"""tools/brain_publish.py: applies proposals, holds, rolls back, records receipts.

Every test runs on a temporary copy of vault-template/ with the fixture intake note
(fake Acme data) and proposals built here."""

import ast
import contextlib
import errno
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _util  # noqa: F401
import brain_publish as bp
import brain_validate as bv

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).parent / "fixtures" / "intake"
INTAKE_NAME = "2026-01-15-0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f-coder.md"
EID = "0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f"
EID2 = "1f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f"
PROJECT = "projects/example-acme-website.md"
MARK = "zqxmarker"
BOOKKEEPING = {bp.LEDGER, bp.RECEIPTS, bp.HOLDS}
POSIX = os.name != "nt"
NOTE = ("---\ntitle: Acme launch plan\ndate: 2026-01-16\ntype: project\ncategory: projects\n"
        "---\n\n# Acme launch plan\n\nLaunch steps for `www.example.test`. " + MARK + "\n")
APPEND = {"op": "append_under_heading", "path": PROJECT, "heading": "## Completed and verified",
          "text": "- 2026-01-16: Launch checklist signed off. (verified_direct, checklist)"}
REPLACE = {"op": "replace_once", "path": PROJECT,
           "old_text": "Sam confirms the contact form fix on staging, then the launch date is set.",
           "new_text": "Alex sets the launch date."}


def sha(data) -> str:
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode("utf-8")).hexdigest()


def snapshot(root) -> dict:
    """Every file (bytes) and folder below root, without following symlinks."""
    out = {}
    for folder, dirs, files in os.walk(root):
        rel = os.path.relpath(folder, root).replace(os.sep, "/")
        for name in dirs:
            out[(rel + "/" + name).lstrip("./")] = "dir"
        for name in files:
            path = os.path.join(folder, name)
            key = (rel + "/" + name).lstrip("./") if rel != "." else name
            out[key] = ("link:" + os.readlink(path) if os.path.islink(path)
                        else Path(path).read_bytes())
    return out


class Vault(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = os.path.realpath(tmp.name)
        self.vault = os.path.join(self.base, "vault")
        shutil.copytree(ROOT / "vault-template", self.vault)
        self.intake = (FIX / INTAKE_NAME).read_text(encoding="utf-8")
        self.write("intake/" + INTAKE_NAME, self.intake)
        second = self.intake.replace(EID, EID2)
        self.intake2 = INTAKE_NAME.replace(EID, EID2)
        self.write("intake/" + self.intake2, second)

    # -- helpers -------------------------------------------------------------

    def path(self, rel):
        return os.path.join(self.vault, *rel.split("/"))

    def read(self, rel) -> bytes:
        return Path(self.path(rel)).read_bytes()

    def write(self, rel, text):
        Path(self.path(rel)).parent.mkdir(parents=True, exist_ok=True)
        Path(self.path(rel)).write_text(text, encoding="utf-8")

    def target_hash(self, rel=PROJECT):
        return sha(self.read(rel))

    def proposal(self, pid, ops, mode="auto_apply", level="verified_direct", events=(EID,),
                 status="pending", source_sha=None):
        """Write intake/proposals/2026-01-16-<pid>.md and return its vault path."""
        lines = []
        for eid in events:
            name = INTAKE_NAME.replace(EID, eid)
            lines += [f"  - event_id: {eid}", f"    intake_path: intake/{name}",
                      f'    source_sha256: "{source_sha or sha(self.read("intake/" + name))}"']
        ops = [dict(op) for op in ops]
        for op in ops:
            if op["op"] == "create_file":
                op["expected_sha256"] = None
            elif "expected_sha256" not in op:
                op["expected_sha256"] = self.target_hash(op["path"])
        holds = ("\n## Review Holds\n\n- Rewrites existing text, so a human must approve.\n"
                 if mode == "review_hold" else "")
        text = (f"---\nschema_version: 1\nproposal_id: {pid}\n"
                f'created_at: "2026-01-16T07:30:00+00:00"\ncreated_by: curator\n'
                f"mode: {mode}\nstatus: {status}\nsource_events:\n" + "\n".join(lines)
                + f"\n---\n\n# Proposal: {pid}\n\n## Claims & Provenance\n\n"
                "| claim | verification | source | learned_on | true_as_of | quote"
                " | disposition |\n"
                "| --- | --- | --- | --- | --- | --- | --- |\n"
                f"| Launch is on track | {level} | intake/{INTAKE_NAME} | 2026-01-15 | 2026-01-15"
                " | \"on track\" | apply |\n\n## Operations\n\n```json\n"
                + json.dumps({"operations": ops}, indent=1) + "\n```\n" + holds)
        rel = f"intake/proposals/2026-01-16-{pid}.md"
        self.write(rel, text)
        return rel

    def publish(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = bp.main(["--vault", self.vault, *args])
        text = out.getvalue() + err.getvalue()
        self.assertNotIn("Traceback", text)
        self.assertNotIn(MARK, text)
        return code, out.getvalue(), err.getvalue()

    def results(self, *args):
        code, out, _ = self.publish(*args, "--json")
        data = json.loads(out)
        return code, {r["path"]: r for r in data["results"]}, data

    def ledger(self):
        path = self.path(bp.LEDGER)
        if not os.path.exists(path):
            return []
        return [json.loads(line) for line in Path(path).read_text("utf-8").splitlines()]

    def assert_valid(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(bv.main([self.vault, "--strict"]), 0, out.getvalue())

    def assert_untouched(self, before, proposals=(), status="rejected"):
        """Nothing changed but the bookkeeping files and the status line of proposals."""
        after = snapshot(self.vault)
        skip = BOOKKEEPING | set(proposals)
        self.assertEqual({k: v for k, v in after.items() if k not in skip},
                         {k: v for k, v in before.items() if k not in skip})
        for rel in proposals:
            old, new = before[rel].decode().split("\n"), after[rel].decode().split("\n")
            diff = [(a, b) for a, b in zip(old, new, strict=True) if a != b]
            self.assertEqual(diff, [(next(x for x in old if x.startswith("status:")),
                                     f"status: {status}")])


class ApplyTests(Vault):
    def test_create_and_append_applied(self):
        rel = self.proposal("acme-launch", [
            {"op": "create_file", "path": "projects/acme-launch.md", "content": NOTE}, APPEND])
        code, results, _ = self.results()
        self.assertEqual(code, 0)
        self.assertEqual(results[rel]["status"], "applied")
        self.assertEqual(results[rel]["ops"], 2)
        self.assertEqual(self.read("projects/acme-launch.md").decode(), NOTE)
        project = self.read(PROJECT).decode()
        self.assertIn("reviewed. (verified_direct, merged change in `acme/website`)\n"
                      + APPEND["text"] + "\n\n## Unknowns", project)
        index = self.read("_index/projects.md").decode()
        self.assertTrue(index.endswith("## All notes\n\n- [[projects/acme-launch|Acme launch plan]]"
                                       "\n- [[projects/example-acme-website|Example - Acme"
                                       " website]]\n"))
        self.assertIn("status: applied\n", self.read(rel).decode())
        self.assertEqual([r["status"] for r in self.ledger()], ["applied"])
        receipts = self.read(bp.RECEIPTS).decode()
        self.assertIn(f"| {EID} | intake/{INTAKE_NAME} | {sha(self.intake)} | applied |"
                      " acme-launch |", receipts)
        self.assert_valid()  # the post-apply state passes brain_validate --strict
        self.assertEqual(self.publish()[0], 0)  # nothing left to do
        self.assertEqual(len(self.ledger()), 1)

    def test_validator_cli_strict_after_apply(self):
        self.proposal("acme-append", [APPEND])
        self.assertEqual(self.publish()[0], 0)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(bv.main([self.vault, "--strict"]), 0, out.getvalue())


class StaleTests(Vault):
    def test_stale_source_hash(self):
        before_target = self.read(PROJECT)
        rel = self.proposal("acme-stale-source", [APPEND], source_sha="0" * 64)
        before = snapshot(self.vault)
        code, results, _ = self.results()
        self.assertEqual(code, 1)
        self.assertEqual(results[rel]["status"], "stale_hash")
        self.assertEqual(results[rel]["findings"], [{"rule": "source-hash-mismatch", "op": None}])
        self.assertEqual(self.read(PROJECT), before_target)
        self.assert_untouched(before, [rel])

    def test_stale_target_hash(self):
        rel = self.proposal("acme-stale-target", [dict(APPEND, expected_sha256="a" * 64)])
        before = snapshot(self.vault)
        code, results, _ = self.results()
        self.assertEqual(code, 1)
        self.assertEqual(results[rel]["status"], "stale_hash")
        self.assertEqual(results[rel]["findings"], [{"rule": "expected-hash-mismatch", "op": 0}])
        self.assert_untouched(before, [rel])
        create = self.proposal("acme-create-exists", [
            {"op": "create_file", "path": PROJECT, "content": NOTE}])
        before = snapshot(self.vault)
        self.assertEqual(self.results()[1][create]["status"], "stale_hash")
        self.assert_untouched(before, [create])


class ForbiddenTests(Vault):
    def test_forbidden_targets_are_invalid(self):
        outside = os.path.join(self.base, "outside")
        os.mkdir(outside)
        if POSIX:
            os.symlink(outside, self.path("projects/linked"))
        config = json.loads(self.read(bv.CONFIG_PATH))
        config["deny"].append("projects/secret/")
        self.write(bv.CONFIG_PATH, json.dumps(config, indent=2) + "\n")
        targets = ["AGENTS.md", "projects/acme/AGENTS.override.md", "people/CLAUDE.local.md",
                   "projects/x/agents.md", "intake/new.md", "_meta/new.md",
                   "projects/secret/plan.md", "projects/../_meta/x.md", "_index/projects.md",
                   "Dashboard.md"] + (["projects/linked/plan.md"] if POSIX else [])
        for i, target in enumerate(targets):
            with self.subTest(target=target):
                rel = self.proposal(f"acme-forbidden-{i}", [
                    {"op": "create_file", "path": target, "content": NOTE}])
                before = snapshot(self.vault)
                code, results, _ = self.results("--proposal", rel)
                self.assertEqual(code, 1)
                self.assertEqual(results[rel]["status"], "invalid")
                self.assertTrue(results[rel]["findings"])
                self.assert_untouched(before, [rel])
                self.assertEqual(os.listdir(outside), [])


class AuditTests(Vault):
    def test_failed_audit_rolls_everything_back(self):
        bad = "No frontmatter here. " + MARK + "\n"
        rel = self.proposal("acme-bad-note", [
            {"op": "create_file", "path": "projects/new/bad.md", "content": bad}, APPEND])
        before = snapshot(self.vault)
        code, results, _ = self.results()
        self.assertEqual(code, 1)
        self.assertEqual(results[rel]["status"], "audit_failed")
        self.assertIn({"rule": "note-frontmatter", "op": None}, results[rel]["findings"])
        self.assert_untouched(before, [rel])  # target, index, new folder: all restored
        self.assertFalse(os.path.exists(self.path("projects/new")))
        self.assertEqual(self.ledger()[-1]["status"], "audit_failed")

    def test_other_stale_proposal_does_not_fail_the_audit(self):
        first = self.proposal("acme-first", [APPEND])
        second = self.proposal("acme-second", [dict(APPEND, text="- 2026-01-17: Other.")],
                               events=(EID2,))
        code, results, _ = self.results()
        self.assertEqual(results[first]["status"], "applied")
        self.assertEqual(results[second]["status"], "stale_hash")
        self.assertEqual(code, 1)
        self.assert_valid()

    def test_internal_error_rolls_back_without_echo(self):
        rel = self.proposal("acme-crash", [APPEND])
        before = snapshot(self.vault)
        boom = RuntimeError(MARK + " /home/" + "someone/secret")
        with mock.patch.object(bp, "render_index", side_effect=boom):
            code, out, err = self.publish()
        self.assertEqual(code, 2)
        self.assertEqual(err.strip(), "brain_publish: internal error (RuntimeError)")
        self.assertEqual(out, "")
        self.assertEqual(snapshot(self.vault), before)  # rolled back, nothing recorded
        self.assertIn("status: pending", self.read(rel).decode())


class DuplicateTests(Vault):
    def test_same_events_and_rerun_are_skipped(self):
        first = self.proposal("acme-first", [APPEND])
        self.assertEqual(self.publish()[0], 0)
        again = self.proposal("acme-again", [dict(APPEND, text="- 2026-01-17: Again.")])
        before = snapshot(self.vault)
        code, results, _ = self.results()
        self.assertEqual(code, 0)
        self.assertEqual(results[again]["status"], "skipped_duplicate")
        self.assertEqual(results[again]["findings"], [{"rule": "events-applied", "op": None}])
        self.assert_untouched(before, [again])
        # The applied proposal set back to pending no longer matches its applied record
        # (slice 4 fix round: a record counts only while its file is unchanged), so it is
        # not a proven duplicate; it is still never applied again (its target moved on).
        self.write(first, self.read(first).decode().replace("status: applied",
                                                            "status: pending"))
        before = snapshot(self.vault)
        code, results, _ = self.results()
        self.assertEqual(results[first]["status"], "stale_hash")
        self.assert_untouched(before, [first])


class HoldTests(Vault):
    def test_review_hold_then_approve(self):
        rel = self.proposal("acme-resume", [REPLACE], mode="review_hold",
                            level="reported_claim")
        before = snapshot(self.vault)
        code, results, _ = self.results()
        self.assertEqual(code, 0)
        self.assertEqual(results[rel]["status"], "held")
        self.assertIn({"rule": "hold-mode", "op": None}, results[rel]["findings"])
        self.assertIn({"rule": "hold-op", "op": 0}, results[rel]["findings"])
        self.assert_untouched(before, [rel], status="held")
        self.assert_valid()
        lines = len(self.ledger())
        self.assertEqual(self.results()[1], {})  # still held: nothing new recorded
        self.assertEqual(len(self.ledger()), lines)
        code, results, _ = self.results("--proposal", rel, "--approve", "acme-resume",
                                        "--approved-by", "alex")
        self.assertEqual(code, 0)
        self.assertEqual(results[rel]["status"], "applied")
        self.assertEqual(results[rel]["approved_by"], "alex")
        self.assertIn("Alex sets the launch date.", self.read(PROJECT).decode())
        self.assertEqual(self.ledger()[-1]["approved_by"], "alex")
        self.assertIn("| approved by alex |", self.read(bp.RECEIPTS).decode())
        self.assert_valid()

    def test_auto_apply_on_current_state_is_held(self):
        op = {"op": "append_under_heading", "path": "Current State.md",
              "heading": "## Recently closed", "text": "- 2026-01-16: Templates."}
        rel = self.proposal("acme-state", [op])
        code, results, _ = self.results()
        self.assertEqual((code, results[rel]["status"]), (0, "held"))
        self.assertEqual(results[rel]["findings"], [{"rule": "hold-current-state", "op": 0}])

    def test_approve_usage(self):
        self.assertEqual(self.publish("--approve", "acme-x")[0], 2)
        self.assertEqual(self.publish("--approve", "acme-x", "--approved-by", "Alex Q")[0], 2)
        self.assertEqual(self.publish("--approve", "acme-none", "--approved-by", "alex")[0], 2)


class ApplyFailedTests(Vault):
    def test_replace_once_missing_or_repeated(self):
        for name, old in (("missing", "No such sentence."), ("repeated", "verified_direct")):
            with self.subTest(name=name):
                pid = "acme-replace-" + name
                rel = self.proposal(pid, [dict(REPLACE, old_text=old)], mode="review_hold")
                before = snapshot(self.vault)
                code, results, _ = self.results("--proposal", rel)  # fails before any hold
                self.assertEqual(code, 1)
                self.assertEqual(results[rel]["status"], "apply_failed")
                self.assertEqual(results[rel]["findings"], [{"rule": "old-text-count", "op": 0}])
                self.assert_untouched(before, [rel])

    def test_heading_missing(self):
        rel = self.proposal("acme-heading", [dict(APPEND, heading="## Nowhere")])
        code, results, _ = self.results()
        self.assertEqual((code, results[rel]["status"]), (1, "apply_failed"))
        self.assertEqual(results[rel]["findings"], [{"rule": "heading-count", "op": 0}])

    def test_append_text_op(self):
        text = "# T\n\n## A\n\n## B\n- b\n"
        op = {"op": "append_under_heading", "heading": "## A", "text": "- new"}
        self.assertEqual(bp.apply_text_op(text, op, 0), "# T\n\n## A\n\n- new\n\n## B\n- b\n")
        op = dict(op, heading="## B")
        self.assertEqual(bp.apply_text_op(text, op, 0), "# T\n\n## A\n\n## B\n- b\n- new\n")
        fenced = "## A\n```\n## A\n```\n"
        self.assertEqual(bp.apply_text_op(fenced, dict(op, heading="## A"), 0),
                         "## A\n```\n## A\n```\n- new\n")


class IndexTests(Vault):
    def test_template_indexes_match_the_generator(self):
        with bv.VaultRoot(ROOT / "vault-template") as root:
            for category in bv.CANONICAL_FOLDERS:
                with self.subTest(category=category):
                    path = ROOT / "vault-template" / "_index" / f"{category}.md"
                    self.assertEqual(bp.render_index(root, category), path.read_bytes())

    def test_regeneration_is_deterministic(self):
        self.write("projects/b-note.md", NOTE.replace("Acme launch plan", "B | [x]"))
        self.proposal("acme-index", [
            {"op": "create_file", "path": "projects/a/deep.md", "content": NOTE}])
        self.assertEqual(self.publish()[0], 0)
        first = self.read("_index/projects.md")
        self.assertIn(b"- [[projects/a/deep|Acme launch plan]]\n- [[projects/b-note|B x]]\n", first)
        with bv.VaultRoot(self.vault) as root:
            self.assertEqual(bp.render_index(root, "projects"), first)
            self.assertEqual(bp.render_index(root, "projects"), first)

    def test_receipts_header_matches_the_template(self):
        self.assertEqual(bp.render_receipts([]),
                         (ROOT / "vault-template" / "intake" / "RECEIPTS.md").read_bytes())


class DryRunTests(Vault):
    def test_preview_rolls_back_bad_targets_before_trying_the_same_event(self):
        path = "projects/launch/new.md"
        create = {"op": "create_file", "path": path, "content": NOTE}
        first = self.proposal("acme-first", [
            APPEND, dict(create, content=NOTE + "\n[[projects/missing]]\n")])
        second = self.proposal("acme-second", [APPEND, create])
        before = snapshot(self.vault)
        with mock.patch.object(bp.Journal, "__init__", side_effect=AssertionError("disk")), \
                mock.patch.object(bp, "append_ledger", side_effect=AssertionError("append")):
            code, preview, _ = self.results("--dry-run")
        self.assertEqual(snapshot(self.vault), before)
        self.assertEqual(code, 1)
        self.assertEqual(preview[first]["status"], "audit_failed")
        self.assertIn({"rule": "broken-link", "op": None}, preview[first]["findings"])
        self.assertEqual(preview[second]["status"], "applied")
        self.assertEqual(self.results()[1], preview)
        self.assertEqual(self.read(path), NOTE.encode())

    def test_preview_sees_new_directories_and_links_in_later_proposals(self):
        create = {"op": "create_file", "path": "projects/launch/new.md", "content": NOTE}
        first = self.proposal("acme-first", [create])
        second = self.proposal("acme-second", [
            dict(APPEND, text="- See [[projects/launch/new]].")], events=(EID2,))
        before = snapshot(self.vault)
        with mock.patch.object(bp, "render_index", wraps=bp.render_index) as render:
            code, preview, _ = self.results("--dry-run")
        self.assertEqual(snapshot(self.vault), before)
        self.assertEqual(code, 0)
        self.assertEqual(render.call_count, 2)
        self.assertEqual([preview[p]["status"] for p in (first, second)], ["applied"] * 2)
        self.assertEqual(self.results()[1], preview)

    def test_preview_detects_a_new_file_blocking_another_target_directory(self):
        create = {"op": "create_file", "path": "projects/new.md", "content": NOTE}
        self.proposal("acme-first", [create])
        self.proposal("acme-second", [dict(create, path="projects/new.md/other.md")],
                      events=(EID2,))
        before = snapshot(self.vault)
        code, preview, _ = self.results("--dry-run")
        self.assertEqual(snapshot(self.vault), before)
        self.assertEqual(code, 1)
        self.assertEqual([r["status"] for r in preview.values()], ["audit_failed"] * 2)
        self.assertEqual(self.results()[1], preview)

    def test_dry_run_writes_nothing(self):
        applied = self.proposal("acme-first", [
            {"op": "create_file", "path": "projects/acme-launch.md", "content": NOTE}, APPEND])
        held = self.proposal("acme-held", [REPLACE], mode="review_hold", events=(EID2,))
        stale = self.proposal("acme-stale", [dict(APPEND, expected_sha256="b" * 64)],
                              events=(EID2,))
        before = snapshot(self.vault)
        code, results, data = self.results("--dry-run")
        self.assertEqual(snapshot(self.vault), before)
        self.assertTrue(data["dry_run"])
        self.assertEqual(code, 1)
        self.assertEqual({k: v["status"] for k, v in results.items()},
                         {applied: "applied", held: "stale_hash", stale: "stale_hash"})
        self.assertEqual(results[held]["findings"], [{"rule": "expected-hash-mismatch", "op": 0}])
        self.assertEqual(self.results("--dry-run", "--proposal", held)[1][held]["status"],
                         "held")
        code, out, err = self.publish("--dry-run")
        self.assertEqual(snapshot(self.vault), before)
        self.assertIn("dry run:", err)
        self.assertEqual(self.results()[1], results)

    def test_preview_uses_new_target_for_a_later_edit(self):
        path = "projects/new.md"
        create = {"op": "create_file", "path": path, "content": NOTE}
        first = self.proposal("acme-first", [create])
        second = self.proposal("acme-second", [dict(APPEND, path=path, expected_sha256=sha(NOTE),
                                                    heading="# Acme launch plan")], events=(EID2,))
        before = snapshot(self.vault)
        code, results, _ = self.results("--dry-run")
        self.assertEqual(snapshot(self.vault), before)
        self.assertEqual(code, 0)
        self.assertEqual([results[r]["status"] for r in (first, second)], ["applied", "applied"])
        self.assertEqual(self.results()[1], results)
        self.assertIn(APPEND["text"].encode(), self.read(path))

    def test_preview_does_not_apply_held_edits(self):
        first = self.proposal("acme-first", [REPLACE], mode="review_hold")
        create = {"op": "create_file", "path": "projects/new.md", "content": NOTE}
        second = self.proposal("acme-second", [create], events=(EID2,))
        # The same target as the held proposal, but no shared event: held until that
        # hold is resolved.
        eid3 = EID.replace("0f8c", "2f8c")
        self.write("intake/" + INTAKE_NAME.replace(EID, eid3), self.intake.replace(EID, eid3))
        third = self.proposal("acme-third", [APPEND], events=(eid3,))
        preview = self.results("--dry-run")[1]
        self.assertEqual(preview[first]["status"], "held")
        self.assertEqual(preview[second]["status"], "applied")
        self.assertEqual((preview[third]["status"], preview[third]["findings"]),
                         ("held", [{"rule": "hold-overlaps-held", "op": None}]))
        self.assertEqual(self.results()[1], preview)

    def test_preview_catches_competing_creates(self):
        create = {"op": "create_file", "path": "projects/new.md", "content": NOTE}
        self.proposal("acme-first", [create])
        second = self.proposal("acme-second", [create], events=(EID2,))
        code, results, _ = self.results("--dry-run")
        self.assertEqual(code, 1)
        self.assertEqual(results[second]["findings"], [{"rule": "create-exists", "op": 0}])
        self.assertEqual(self.results()[1], results)

    def test_preview_carries_a_hold_across_revisions(self):
        first = self.proposal("acme-update", [REPLACE], mode="review_hold")
        Path(self.path(first)).rename(self.path(first.replace("2026-01-16", "2026-01-15")))
        second = self.proposal("acme-update", [APPEND], events=(EID2,))
        preview = self.results("--dry-run")[1]
        self.assertEqual(preview[second]["status"], "held")
        self.assertEqual(preview[second]["findings"], [{"rule": "hold-after-hold", "op": None}])
        self.assertEqual(self.ledger(), [])
        self.assertEqual(self.results()[1], preview)


class OutputTests(Vault):
    def test_json_shape(self):
        rel = self.proposal("acme-json", [APPEND])
        code, out, _ = self.publish("--json")
        data = json.loads(out)
        self.assertEqual(set(data), {"ok", "exit_code", "dry_run", "results", "counts",
                                     "findings"})
        self.assertEqual((data["ok"], data["exit_code"], code), (True, 0, 0))
        self.assertEqual(set(data["counts"]), set(bp.STATUSES))
        self.assertEqual(data["results"], [{"path": rel, "status": "applied",
                                            "proposal_id": "acme-json", "ops": 1,
                                            "findings": []}])

    def test_text_names_only_rule_file_and_op(self):
        rel = self.proposal("acme-text", [dict(APPEND, expected_sha256="c" * 64)])
        code, out, _ = self.publish()
        self.assertEqual(code, 1)
        self.assertEqual(out, f"{rel}: stale_hash (1 op(s)) [expected-hash-mismatch] op 0\n")
        self.assertNotIn("c" * 64, out)


class ExitCodeTests(Vault):
    def test_nothing_to_do(self):
        self.assertEqual(self.publish(), (0, "", "brain_publish: nothing to do\n"))

    def test_missing_or_bad_config_refuses_everything(self):
        self.proposal("acme-config", [APPEND])
        os.remove(self.path(bv.CONFIG_PATH))
        before = snapshot(self.vault)
        code, out, _ = self.publish()
        self.assertEqual(code, 2)
        self.assertIn("[config-missing]", out)
        self.assertEqual(snapshot(self.vault), before)
        config = json.loads((ROOT / "vault-template" / bv.CONFIG_PATH).read_text("utf-8"))
        for broken in ({k: v for k, v in config.items() if k != "approval"},
                       dict(config, approval=dict(config["approval"], default="sometimes")),
                       dict(config, writable_roots="projects/")):
            with self.subTest(broken=sorted(broken)):
                self.write(bv.CONFIG_PATH, json.dumps(broken))
                before = snapshot(self.vault)
                code, out, _ = self.publish()
                self.assertEqual(code, 2)
                self.assertTrue("[config-approval]" in out or "[config-json]" in out)
                self.assertEqual(snapshot(self.vault), before)

    def test_usage_errors(self):
        self.assertEqual(self.publish("--proposal", "projects/x.md")[0], 2)
        self.assertEqual(self.publish("--proposal", "intake/proposals/none.md")[0], 2)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(bp.main(["--vault", os.path.join(self.base, "nope")]), 2)
            self.assertEqual(bp.main([]), 2)

    def test_symlinked_vault_is_refused(self):
        if not POSIX:
            self.skipTest("symlinks")
        link = os.path.join(self.base, "vlink")
        os.symlink(self.vault, link)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(bp.main(["--vault", link]), 2)
        self.assertIn("[symlink]", out.getvalue())


class LedgerTests(Vault):
    def test_full_ledger_refuses_before_mutating_any_proposal(self):
        self.proposal("acme-first", [APPEND])
        held = self.proposal("acme-held", [REPLACE], mode="review_hold", events=(EID2,))
        self.assertEqual(self.publish("--proposal", held)[0], 0)
        # Leave just one byte. Count original bytes, including legal JSON whitespace.
        raw = self.read(bp.LEDGER)
        self.write(bp.LEDGER, " " * 256 + raw.decode())
        before = snapshot(self.vault)
        with mock.patch.object(bp, "MAX_LEDGER_BYTES", len(raw) + 257):
            for args in ((), ("--dry-run",), ("--proposal", held, "--approve", "acme-held",
                                               "--approved-by", "alex")):
                with self.subTest(args=args):
                    code, results, data = self.results(*args)
                    self.assertEqual((code, results), (2, {}))
                    self.assertEqual([f["rule"] for f in data["findings"]], ["ledger-full"])
                    self.assertEqual(snapshot(self.vault), before)
            self.assertEqual(self.publish("--proposal", held)[0], 0)  # no new receipt

    def test_approval_receipt_size_check_counts_held_sha256(self):
        # The receipt of an approved held proposal carries held_sha256 (and approved_by).
        # The pre-apply check must count both, or a ledger near its limit lets the note
        # change and then refuses the receipt (Codex audit P1 on 9577ac2).
        held = self.proposal("acme-held", [REPLACE], mode="review_hold")
        self.assertEqual(self.publish("--proposal", held)[0], 0)
        approve = ("--proposal", held, "--approve", "acme-held", "--approved-by", "alex")
        # Measure the real approval receipt in an independent copy.
        copy = os.path.join(self.base, "copy")
        shutil.copytree(self.vault, copy)
        with mock.patch.object(self, "vault", copy):
            start = len(self.read(bp.LEDGER))
            self.assertEqual(self.publish(*approve)[0], 0)
            receipt = self.ledger()[-1]
            self.assertIn("held_sha256", receipt)
            limit = len(self.read(bp.LEDGER))
        self.assertEqual(len(self.read(bp.LEDGER)), start)
        before = snapshot(self.vault)
        with mock.patch.object(bp, "MAX_LEDGER_BYTES", limit - 1):
            for args in (("--dry-run",) + approve, approve):
                with self.subTest(args=args):
                    code, results, data = self.results(*args)
                    self.assertEqual((code, results), (2, {}))
                    self.assertEqual([f["rule"] for f in data["findings"]], ["ledger-full"])
                    self.assertEqual(snapshot(self.vault), before)  # no note changed
        with mock.patch.object(bp, "MAX_LEDGER_BYTES", limit):  # fits exactly
            code, results, _ = self.results(*approve)
        self.assertEqual((code, results[held]["status"]), (0, "applied"))
        self.assertEqual(len(self.read(bp.LEDGER)), limit)
        self.assertEqual(self.ledger()[-1]["held_sha256"], receipt["held_sha256"])
        self.assertEqual(self.ledger()[-1]["approved_by"], "alex")
        self.assert_valid()

    def test_one_receipt_fits_exactly_then_next_proposal_waits(self):
        first = self.proposal("acme-one", [APPEND])
        second = self.proposal("acme-two", [REPLACE], mode="review_hold", events=(EID2,))
        # Measure a real applied receipt in an independent copy.
        copy = os.path.join(self.base, "copy")
        shutil.copytree(self.vault, copy)
        with mock.patch.object(self, "vault", copy):
            self.assertEqual(self.publish("--proposal", first)[0], 0)
            limit = len(self.read(bp.LEDGER))
        before = snapshot(self.vault)
        with mock.patch.object(bp, "MAX_LEDGER_BYTES", limit):
            for args in (("--dry-run",), ()):
                code, results, data = self.results(*args)
                self.assertEqual(code, 2)
                self.assertEqual(list(results), [first])
                self.assertEqual(results[first]["status"], "applied")
                self.assertEqual(data["findings"][0]["rule"], "ledger-full")
                if args:
                    self.assertEqual(snapshot(self.vault), before)
            self.assertEqual(len(self.read(bp.LEDGER)), limit)
            self.assertEqual(self.read(second), before[second])
            self.assertIn(EID.encode(), self.read(bp.RECEIPTS))
            self.assertEqual(self.publish("--proposal", first)[0], 0)
            self.assertEqual(self.results()[2]["findings"][0]["rule"], "ledger-full")

    def test_held_proposal_stays_pending_if_receipt_would_not_fit(self):
        self.proposal("acme-review", [REPLACE], mode="review_hold")
        before = snapshot(self.vault)
        with mock.patch.object(bp, "MAX_LEDGER_BYTES", 1):
            code, results, data = self.results()
        self.assertEqual((code, results), (2, {}))
        self.assertEqual(data["findings"][0]["rule"], "ledger-full")
        self.assertEqual(snapshot(self.vault), before)

    def test_ledger_is_append_only(self):
        self.proposal("acme-one", [dict(APPEND, expected_sha256="d" * 64)])
        self.publish()
        first = self.read(bp.LEDGER)
        self.assertEqual(len(first.splitlines()), 1)
        self.proposal("acme-two", [APPEND], events=(EID2,))
        self.assertEqual(self.publish()[0], 0)
        second = self.read(bp.LEDGER)
        self.assertTrue(second.startswith(first))
        self.assertEqual([r["status"] for r in self.ledger()], ["stale_hash", "applied"])
        for record in self.ledger():
            self.assertEqual(set(record) - {"approved_by"},
                             {"ts", "proposal_id", "proposal_path", "proposal_sha256",
                              "status", "ops", "rules", "events"})
            self.assertNotIn(MARK, json.dumps(record))

    def test_corrupt_ledger_refuses(self):
        self.proposal("acme-one", [APPEND])
        self.write(bp.LEDGER, '{"status": "applied"\n')
        before = snapshot(self.vault)
        code, out, _ = self.publish()
        self.assertEqual(code, 2)
        self.assertIn("[ledger-invalid]", out)
        self.assertEqual(snapshot(self.vault), before)

    def test_unmarkable_failure_is_recorded_once(self):
        self.write("intake/proposals/2026-01-16-broken.md", "---\nstatus: [\n---\n")
        self.assertEqual(self.publish()[0], 1)
        self.assertEqual(self.publish()[0], 1)
        self.assertEqual([r["status"] for r in self.ledger()], ["invalid"])
        self.assert_valid_except_broken()

    def assert_valid_except_broken(self):
        found = bv.validate_vault(self.vault)
        self.assertEqual({f.path for f in found}, {"intake/proposals/2026-01-16-broken.md"})


@unittest.skipUnless(POSIX and bp.fcntl is not None, "needs fcntl.flock")
class LockTests(Vault):
    def test_lock_errors_fail_closed(self):
        self.proposal("acme-lock", [APPEND])
        before = snapshot(self.vault)
        with mock.patch.object(bp.fcntl, "flock", side_effect=OSError(errno.ENOLCK, MARK)):
            code, out, _ = self.publish()
        self.assertEqual(code, 2)
        self.assertIn("[lock-failed]", out)
        self.assertEqual(snapshot(self.vault), before)

    def test_busy(self):
        self.proposal("acme-lock", [APPEND])
        before = snapshot(self.vault)
        fd = os.open(self.path("_meta"), os.O_RDONLY)
        self.addCleanup(os.close, fd)
        bp.fcntl.flock(fd, bp.fcntl.LOCK_EX)
        with mock.patch.dict(os.environ, {bp.LOCK_TIMEOUT_ENV: "0"}):
            code, out, _ = self.publish()
        self.assertEqual(code, 2)
        self.assertIn("[busy]", out)
        self.assertEqual(snapshot(self.vault), before)
        with mock.patch.dict(os.environ, {bp.LOCK_TIMEOUT_ENV: "nan"}):
            self.assertEqual(self.publish()[0], 2)


class DocsTests(unittest.TestCase):
    def test_every_rule_and_status_is_documented(self):
        source = (ROOT / "tools" / "brain_publish.py").read_text(encoding="utf-8")
        doc = (ROOT / "docs" / "publisher.md").read_text(encoding="utf-8")
        rules = {"status-not-updated", "file-error"}  # appended, or chosen at run time
        for node in ast.walk(ast.parse(source)):
            # (rule, op index or None) pairs; a second string means it is not a rule.
            if (isinstance(node, ast.Tuple) and len(node.elts) == 2
                    and isinstance(node.elts[0], ast.Constant)
                    and isinstance(node.elts[0].value, str)
                    and re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", node.elts[0].value)
                    and not (isinstance(node.elts[1], ast.Constant)
                             and isinstance(node.elts[1].value, str))):
                rules.add(node.elts[0].value)
            if (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "_finding"
                    and isinstance(node.args[0], ast.Constant)):
                rules.add(node.args[0].value)
            if (isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "Finding"
                    and len(node.args) >= 3 and isinstance(node.args[2], ast.Constant)):
                rules.add(node.args[2].value)
        self.assertGreater(len(rules), 15)
        for rule in sorted(rules) + list(bp.STATUSES):
            with self.subTest(rule=rule):
                self.assertIn(f"`{rule}`", doc)


if __name__ == "__main__":
    unittest.main()
