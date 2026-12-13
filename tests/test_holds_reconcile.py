"""Slice A: holds scoped to source events and targets, integrity holds that --approve
cannot clear, and --reconcile for an orphaned applied record or file. Slice A2: a stale
or invalid outcome lifts only a hold's targets, and --reject lifts a hold for good.

Synthetic data only: the fixture intake notes and proposals of test_publish."""

import json
import os
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

import _util  # noqa: F401
import brain_publish as bp
from test_publish import APPEND, EID, EID2, INTAKE_NAME, PROJECT, snapshot
from test_slice3_fix_round import FixVault

HOLD_ONLY = dict(APPEND, text="- 2026-01-16: Held for review. (verified_direct, checklist)")
APPROVE = ("--approved-by", "alex")
CREATE = {"op": "create_file", "path": "projects/new.md",
          "content": "---\ntitle: New\ndate: 2026-01-16\ntype: project\ncategory: projects\n"
                     "---\n\n# New\n\nAcme notes.\n"}


class HoldVault(FixVault):
    def retype(self, rel, new_rel=None, pid=None, status=None, mode=None):
        """Rewrite a proposal file (moved to new_rel) with another proposal_id, status
        or mode; everything else stays byte for byte."""
        text = self.read(rel).decode()
        if pid is not None:
            old = next(line for line in text.splitlines() if line.startswith("proposal_id:"))
            text = text.replace(old, f"proposal_id: {pid}").replace(
                "# Proposal: " + old.split(": ", 1)[1], "# Proposal: " + pid)
        if status is not None:
            old = next(line for line in text.splitlines() if line.startswith("status:"))
            text = text.replace(old, f"status: {status}")
        if mode is not None:
            text = text.replace("mode: review_hold", f"mode: {mode}").replace(
                "\n## Review Holds\n\n- Rewrites existing text, so a human must approve.\n", "")
        new_rel = new_rel or rel
        if new_rel != rel:
            os.remove(self.path(rel))
        self.write(new_rel, text)
        return new_rel

    def held_append(self, pid="acme-held"):
        """A proposal held only for its mode: the same text under auto_apply applies."""
        rel = self.proposal(pid, [HOLD_ONLY], mode="review_hold")
        code, data = self.run_json()
        self.assertEqual((code, data["results"][0]["status"]), (0, "held"))
        self.assertEqual(data["results"][0]["findings"], [{"rule": "hold-mode", "op": None}])
        return rel

    def findings(self, data, rel):
        result = next(r for r in data["results"] if r["path"] == rel)
        return result["status"], [f["rule"] for f in result["findings"]]

    def holds_file(self):
        path = self.path(bp.HOLDS)
        if not os.path.exists(path):
            return []
        return [json.loads(line) for line in Path(path).read_text("utf-8").splitlines()]


# --------------------------------------------------------------------------
# P0 1: holds are scoped to source events and target files
# --------------------------------------------------------------------------

class ScopedHoldTests(HoldVault):
    def test_a_new_proposal_id_with_the_same_events_and_ops_is_held(self):
        self.held_append()
        before = self.read(PROJECT)
        copy = self.proposal("acme-copy", [HOLD_ONLY])  # auto_apply, same events and ops
        code, data = self.run_json()
        self.assertEqual(code, 0)
        self.assertEqual(self.findings(data, copy), ("held", ["hold-overlaps-held"]))
        self.assertEqual(self.read(PROJECT), before)
        self.assertEqual(self.status_of(copy), "status: held")

    def test_a_renamed_copy_with_a_new_proposal_id_is_held(self):
        rel = self.held_append()
        before = self.read(PROJECT)
        moved = self.retype(rel, "intake/proposals/2026-01-16-acme-renamed.md",
                            pid="acme-renamed", status="pending", mode="auto_apply")
        code, data = self.run_json()
        self.assertEqual(self.findings(data, moved), ("held", ["hold-overlaps-held"]))
        self.assertEqual(self.read(PROJECT), before)

    def test_deleted_ledger_line_and_status_reset_to_pending_is_still_held(self):
        rel = self.held_append()
        self.assertEqual([r["status"] for r in self.holds_file()], ["held"])
        Path(self.path(bp.LEDGER)).write_bytes(b"")  # the held receipt is gone
        self.retype(rel, status="pending", mode="auto_apply")
        before = self.read(PROJECT)
        code, data = self.run_json()
        self.assertEqual(self.findings(data, rel), ("held", ["hold-after-hold"]))
        self.assertEqual(self.read(PROJECT), before)
        # A new-ID copy is held too: the hold memory still knows the held events.
        copy = self.proposal("acme-copy", [HOLD_ONLY])
        code, data = self.run_json()
        self.assertEqual(self.findings(data, copy), ("held", ["hold-overlaps-held"]))
        self.assertEqual(self.read(PROJECT), before)

    def test_deleted_hold_memory_still_holds_through_the_ledger(self):
        rel = self.held_append()
        os.remove(self.path(bp.HOLDS))
        self.retype(rel, status="pending", mode="auto_apply")
        code, data = self.run_json()
        self.assertEqual(self.findings(data, rel), ("held", ["hold-after-hold"]))

    def test_the_same_proposal_id_with_a_changed_file_name_date_is_held(self):
        rel = self.held_append()
        before = self.read(PROJECT)
        moved = self.retype(rel, rel.replace("2026-01-16", "2026-01-17"), status="pending",
                            mode="auto_apply")
        code, data = self.run_json()
        self.assertEqual(self.findings(data, moved), ("held", ["hold-after-hold"]))
        self.assertEqual(self.read(PROJECT), before)

    def test_a_byte_identical_copy_is_never_superseded_or_applied(self):
        rel = self.held_append()
        copy = rel.replace("2026-01-16", "2026-01-17")
        Path(self.path(copy)).write_bytes(self.read(rel))
        before = self.read(PROJECT)
        code, data = self.run_json()
        self.assertEqual(self.findings(data, copy), ("held", ["hold-mode"]))
        self.assertEqual(self.read(PROJECT), before)
        self.retype(copy, status="pending", mode="auto_apply")
        code, data = self.run_json()
        self.assertEqual(self.findings(data, copy), ("held", ["hold-after-hold"]))
        # Each copy is approved on its own, after its own hold receipt.
        code, data = self.run_json("--proposal", copy, "--approve", "acme-held", *APPROVE)
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))

    def test_a_shared_target_alone_is_held(self):
        self.held_append()
        eid3 = EID.replace("0f8c", "2f8c")
        self.write("intake/" + INTAKE_NAME.replace(EID, eid3), self.intake.replace(EID, eid3))
        other = self.proposal("acme-other", [APPEND], events=(eid3,))
        code, data = self.run_json()
        self.assertEqual(self.findings(data, other), ("held", ["hold-overlaps-held"]))

    def test_unrelated_proposals_still_apply(self):
        self.held_append()
        other = self.proposal("acme-other", [CREATE], events=(EID2,))
        code, data = self.run_json()
        self.assertEqual(self.findings(data, other), ("applied", []))

    def test_approving_an_overlapping_copy_resolves_the_held_proposal(self):
        rel = self.held_append()
        copy = self.proposal("acme-copy", [HOLD_ONLY])
        self.run_json()
        code, data = self.run_json("--proposal", copy, "--approve", "acme-copy", *APPROVE)
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))
        # The held original is now a duplicate: rejected unchanged, so its hold is
        # resolved in both stores, and the next proposal on that target applies.
        code, data = self.run_json()
        self.assertEqual(self.findings(data, rel), ("skipped_duplicate", ["events-applied"]))
        self.assertEqual(self.ledger()[-1]["held_sha256"], self.holds_file()[0]["proposal_sha256"])
        self.assertEqual(self.holds_file()[-1]["status"], "skipped_duplicate")
        later = self.proposal("acme-later", [dict(APPEND, text="- later")], events=(EID2,))
        code, data = self.run_json()
        self.assertEqual(self.findings(data, later), ("applied", []))

    def test_a_held_proposal_edited_into_a_rejection_keeps_its_hold(self):
        rel = self.held_append()
        self.retype(rel, pid="Not A Slug")  # invalid: rejected, but not unchanged
        code, data = self.run_json()
        self.assertEqual(data["results"][0]["status"], "invalid")
        copy = self.proposal("acme-copy", [HOLD_ONLY])
        code, data = self.run_json()
        self.assertEqual(self.findings(data, copy), ("held", ["hold-overlaps-held"]))

    def test_held_receipts_record_hashed_targets_only(self):
        self.held_append()
        record = self.ledger()[-1]
        self.assertEqual(record["target_refs"], [bp._target_ref(PROJECT)])
        self.assertNotIn(PROJECT, json.dumps(record))
        self.assertEqual(self.holds_file(), [record])

    def test_a_malformed_hold_memory_refuses_the_run(self):
        self.proposal("acme-one", [APPEND])
        self.write(bp.HOLDS, "{}\n")
        before = snapshot(self.vault)
        code, data = self.run_json()
        self.assertEqual(code, 2)
        self.assertEqual([f["rule"] for f in data["findings"]], ["holds-invalid"])
        self.assertEqual(snapshot(self.vault), before)

    def test_preview_matches_the_run(self):
        self.held_append()
        copy = self.proposal("acme-copy", [HOLD_ONLY])
        preview = self.run_json("--dry-run")[1]["results"]
        self.assertEqual(self.findings({"results": preview}, copy),
                         ("held", ["hold-overlaps-held"]))
        self.assertEqual(self.run_json()[1]["results"], preview)


# --------------------------------------------------------------------------
# P0 2: integrity holds and --reconcile
# --------------------------------------------------------------------------

class IntegrityHoldTests(HoldVault):
    def orphan(self):
        """acme-one applied, then its file renamed: the applied record names a file
        that is gone, so acme-one and its event are an integrity hold. Returns the
        renamed file and a proposal sharing the event, held for it."""
        rel = self.proposal("acme-one", [APPEND])
        self.assertEqual(self.run_json()[1]["results"][0]["status"], "applied")
        moved = rel.replace("2026-01-16", "2026-01-17")
        os.rename(self.path(rel), self.path(moved))
        second = self.proposal("acme-two", [dict(APPEND, text="- 2026-01-16: Again.")])
        code, data = self.run_json()
        self.assertEqual(self.findings(data, second), ("held", ["hold-unrecorded-applied"]))
        return moved, second

    def test_hold_kinds_are_split_explicitly(self):
        self.assertIn("hold-unrecorded-applied", bp.INTEGRITY_HOLDS)
        self.assertFalse(bp.REVIEWABLE_HOLDS & bp.INTEGRITY_HOLDS)
        for rule in ("hold-mode", "hold-after-hold", "hold-overlaps-held", "awaiting-approval"):
            self.assertIn(rule, bp.REVIEWABLE_HOLDS)
        holds = [("hold-mode", None), ("hold-unrecorded-applied", None), ("hold-new", None)]
        self.assertEqual(bp._unapprovable(holds), holds[1:])  # unknown: fail closed

    def test_approve_cannot_clear_an_integrity_hold(self):
        _, second = self.orphan()
        before = snapshot(self.vault)
        code, _, err = self.publish("--proposal", second, "--approve", "acme-two", *APPROVE)
        self.assertEqual(code, 2)
        self.assertIn("integrity hold", err)
        self.assertEqual(snapshot(self.vault), before)

    def test_approval_inside_the_publisher_still_refuses_an_integrity_hold(self):
        _, second = self.orphan()
        before = self.read(PROJECT)

        def approve_anyway(publisher, loaded, args):
            publisher.approve_path = loaded[0].rel

        with mock.patch.object(bp, "_check_approval", approve_anyway):
            code, data = self.run_json("--proposal", second, "--approve", "acme-two", *APPROVE)
        self.assertEqual(self.read(PROJECT), before)
        self.assertNotIn("applied", [r["status"] for r in data["results"]])

    def test_reconcile_binds_the_orphan_and_nothing_is_applied_twice(self):
        moved, second = self.orphan()
        before = snapshot(self.vault)
        code, data = self.run_json("--reconcile", "acme-one", *APPROVE)
        self.assertEqual(code, 0)
        self.assertEqual(data["results"], [{"path": moved, "status": "applied",
                                            "proposal_id": "acme-one", "ops": 1,
                                            "findings": [{"rule": "reconciled-bound",
                                                          "op": None}],
                                            "approved_by": "alex"}])
        after = snapshot(self.vault)
        changed = {k for k in after if after.get(k) != before.get(k)}
        self.assertEqual(changed, {bp.LEDGER, bp.RECEIPTS})  # nothing published
        record = self.ledger()[-1]
        self.assertEqual((record["proposal_path"], record["rules"], record["approved_by"]),
                         (moved, ["reconciled-bound"], "alex"))
        self.assertEqual(record["proposal_sha256"], self.ledger()[0]["proposal_sha256"])
        project = self.read(PROJECT)
        code, data = self.run_json()
        self.assertEqual(self.findings(data, second), ("skipped_duplicate", ["events-applied"]))
        self.assertEqual(self.read(PROJECT), project)
        again = self.proposal("acme-one", [APPEND])  # the same proposal_id again
        code, data = self.run_json()
        self.assertEqual(self.findings(data, again), ("skipped_duplicate", ["proposal-applied"]))
        self.assertEqual(self.read(PROJECT), project)
        code, data = self.run_json()
        self.assertEqual((code, data["results"]), (0, []))  # nothing left to do
        self.assert_valid()

    def test_reconcile_refuses_unknown_non_orphan_and_mismatched(self):
        moved, _ = self.orphan()
        applied = self.proposal("acme-fine", [CREATE], events=(EID2,))
        self.assertEqual(self.findings(self.run_json("--proposal", applied)[1], applied),
                         ("applied", []))
        Path(self.path(moved)).write_bytes(self.read(moved) + b"\n")  # not what was applied
        before = snapshot(self.vault)
        for pid, message in (("acme-none", "unknown proposal_id"),
                             ("acme-fine", "no integrity hold"),
                             ("acme-one", "hash mismatch")):
            with self.subTest(pid=pid):
                code, out, err = self.publish("--reconcile", pid, *APPROVE)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(message, err)
                self.assertEqual(snapshot(self.vault), before)

    def test_reconcile_supersede_turns_the_integrity_hold_into_a_reviewable_one(self):
        moved, second = self.orphan()
        Path(self.path(moved)).write_bytes(self.read(moved) + b"\n")
        project = self.read(PROJECT)
        code, data = self.run_json("--reconcile", "acme-one", "--supersede", *APPROVE)
        self.assertEqual(code, 0)
        self.assertEqual({(r["status"], r["findings"][0]["rule"]) for r in data["results"]},
                         {("held", "reconciled-superseded")})
        self.assertEqual(self.read(PROJECT), project)
        # Nothing sharing the orphan's id or events is applied without a human...
        again = self.proposal("acme-one", [dict(APPEND, text="- once more")],
                              events=(EID2,))
        copy = self.proposal("acme-three", [dict(APPEND, text="- three")])
        code, data = self.run_json()
        self.assertEqual(self.findings(data, again), ("held", ["hold-after-hold"]))
        self.assertEqual(self.findings(data, copy), ("held", ["hold-overlaps-held"]))
        self.assertEqual(self.read(PROJECT), project)
        # ...and a human can now approve the proposal the integrity hold blocked.
        code, data = self.run_json("--proposal", second, "--approve", "acme-two", *APPROVE)
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))

    def test_an_applied_file_without_a_record_is_superseded_not_bound(self):
        first = self.proposal("acme-first", [dict(APPEND, text="- first")], status="applied")
        second = self.proposal("acme-second", [dict(APPEND, text="- second")])
        code, data = self.run_json()
        self.assertEqual(self.findings(data, second), ("held", ["hold-unrecorded-applied"]))
        code, _, err = self.publish("--reconcile", "acme-first", *APPROVE)
        self.assertEqual(code, 2)
        self.assertIn("--supersede", err)
        code, data = self.run_json("--reconcile", "acme-first", "--supersede", *APPROVE)
        self.assertEqual((code, data["results"][0]["path"]), (0, first))
        code, data = self.run_json()
        self.assertEqual(data["results"], [])  # the orphan is no longer reported
        code, data = self.run_json("--proposal", second, "--approve", "acme-second", *APPROVE)
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))
        code, _, err = self.publish("--reconcile", "acme-first", "--supersede", *APPROVE)
        self.assertEqual(code, 2)  # already reconciled
        self.assertIn("no integrity hold", err)

    def test_reconcile_dry_run_writes_nothing(self):
        self.orphan()
        before = snapshot(self.vault)
        code, data = self.run_json("--reconcile", "acme-one", "--dry-run", *APPROVE)
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))
        code, out, err = self.publish("--reconcile", "acme-one", "--dry-run", *APPROVE)
        self.assertEqual(code, 0)
        self.assertIn("[reconciled-bound]", out)
        self.assertIn("dry run: reconciled, 1 receipt(s) recorded (reconciled-bound);"
                      " nothing published", err)
        self.assertEqual(snapshot(self.vault), before)

    def test_reconcile_usage(self):
        rel = self.proposal("acme-one", [APPEND])
        for args in (("--reconcile", "acme-one"),
                     ("--reconcile", "acme-one", "--approved-by", "Alex Q"),
                     ("--reconcile", "acme-one", "--proposal", rel, *APPROVE),
                     ("--reconcile", "acme-one", "--approve", "acme-one", *APPROVE),
                     ("--supersede", "--approve", "acme-one", *APPROVE)):
            with self.subTest(args=args):
                self.assertEqual(self.publish(*args)[0], 2)

    def test_reviewable_holds_are_still_cleared_by_approve(self):
        self.held_append()
        copy = self.proposal("acme-copy", [HOLD_ONLY])
        self.run_json()
        code, data = self.run_json("--proposal", copy, "--approve", "acme-copy", *APPROVE)
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))
        self.assertIn(HOLD_ONLY["text"].encode(), self.read(PROJECT))


# --------------------------------------------------------------------------
# Slice A2, P1 1: a stale or invalid outcome keeps the source events held
# --------------------------------------------------------------------------

EID3 = EID.replace("0f8c", "2f8c")
EID4 = EID.replace("0f8c", "3f8c")


class StaleHoldTests(HoldVault):
    def event(self, eid):
        self.write("intake/" + INTAKE_NAME.replace(EID, eid), self.intake.replace(EID, eid))
        return eid

    def held_then_stale(self):
        """H is held; an unrelated proposal on the same note is approved; H goes stale.
        Returns H's file."""
        held = self.held_append("acme-held")
        other = self.proposal("acme-other", [dict(APPEND, text="- other")], events=(EID2,))
        code, data = self.run_json()
        self.assertEqual(self.findings(data, other), ("held", ["hold-overlaps-held"]))
        code, data = self.run_json("--proposal", other, "--approve", "acme-other", *APPROVE)
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))
        code, data = self.run_json()
        self.assertEqual(self.findings(data, held), ("stale_hash", ["expected-hash-mismatch"]))
        self.assertEqual(self.status_of(held), "status: rejected")
        return held

    def test_a_reemitted_stale_hold_is_still_held(self):
        self.held_then_stale()
        before = self.read(PROJECT)
        # The curator proposes H's events again under a new id, as auto_apply.
        again = self.proposal("acme-again", [HOLD_ONLY])
        code, data = self.run_json()
        self.assertEqual(code, 0)
        self.assertEqual(self.findings(data, again), ("held", ["hold-overlaps-held"]))
        self.assertEqual(self.read(PROJECT), before)
        # A human approving the new proposal applies the events, which resolves H.
        code, data = self.run_json("--proposal", again, "--approve", "acme-again", *APPROVE)
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))
        later = self.proposal("acme-later", [dict(APPEND, text="- later")],
                              events=(self.event(EID3),))
        self.assertEqual(self.findings(self.run_json()[1], later), ("applied", []))

    def test_a_stale_hold_frees_its_target_for_unrelated_events(self):
        self.held_then_stale()
        unrelated = self.proposal("acme-unrelated", [dict(APPEND, text="- unrelated")],
                                  events=(self.event(EID3),))
        code, data = self.run_json()
        self.assertEqual(self.findings(data, unrelated), ("applied", []))

    def test_a_failed_outcome_of_the_held_version_keeps_its_events(self):
        held = self.held_append("acme-held")
        self.write("intake/" + INTAKE_NAME, self.intake + "\nchanged\n")  # stale source
        code, data = self.run_json()
        self.assertEqual(self.findings(data, held)[0], "stale_hash")
        open_, _, _ = bp.hold_memory(self.ledger())
        hold = open_[held]
        self.assertEqual((hold.events, hold.targets), ({EID}, set()))
        for status in ("invalid", "audit_failed", "apply_failed"):
            records = self.ledger()[:1] + [dict(self.ledger()[-1], status=status)]
            hold = bp.hold_memory(records)[0][held]
            self.assertEqual((hold.events, hold.targets), ({EID}, set()), status)
        records = self.ledger()[:1] + [dict(self.ledger()[-1], status="skipped_duplicate")]
        self.assertEqual(bp.hold_memory(records)[0], {})

    def test_a_target_ref_is_unicode_normalized(self):
        composed = "projects/caf\u00e9-notes.md"
        decomposed = unicodedata.normalize("NFD", composed)
        self.assertNotEqual(composed, decomposed)
        self.assertEqual(bp._target_ref(decomposed), bp._target_ref(composed))
        self.assertEqual(bp._target_ref(decomposed.upper()), bp._target_ref(composed))
        self.assertEqual(bp._target_ref("projects\\CAF\u00c9-notes.md"),
                         bp._target_ref(composed))
        self.assertNotEqual(bp._target_ref("projects/cafe-notes.md"), bp._target_ref(composed))


# --------------------------------------------------------------------------
# Slice A2, P1 2: --reject
# --------------------------------------------------------------------------

class RejectTests(StaleHoldTests):
    def test_reject_unblocks_unrelated_proposals_on_the_target(self):
        held = self.held_append("acme-held")
        later = self.proposal("acme-later", [dict(APPEND, text="- later")],
                              events=(self.event(EID3),))
        preview = self.run_json("--dry-run")[1]
        self.assertEqual(self.findings(preview, later), ("held", ["hold-overlaps-held"]))
        project = self.read(PROJECT)
        code, data = self.run_json("--reject", "acme-held", *APPROVE)
        self.assertEqual(code, 0)
        self.assertEqual(data["results"], [{"path": held, "status": "rejected",
                                            "proposal_id": "acme-held", "ops": 1,
                                            "findings": [{"rule": "rejected-by-human",
                                                          "op": None}],
                                            "approved_by": "alex"}])
        self.assertEqual(self.read(PROJECT), project)  # nothing published
        self.assertEqual(self.status_of(held), "status: rejected")
        for store in (self.ledger(), self.holds_file()):
            record = store[-1]
            self.assertEqual((record["status"], record["rules"], record["approved_by"]),
                             ("rejected", ["rejected-by-human"], "alex"))
            self.assertEqual(record["held_sha256"], store[0]["proposal_sha256"])
            self.assertEqual(bp.hold_memory(store)[0], {})
        self.assertIn("| rejected | acme-held |", self.read(bp.RECEIPTS).decode())
        # The proposal on the same note, with other events, now applies.
        code, data = self.run_json()
        self.assertEqual(self.findings(data, later), ("applied", []))
        self.assertNotIn(held, [r["path"] for r in data["results"]])
        self.assert_valid()

    def test_reject_of_a_stale_proposal_keeps_its_events_turned_down(self):
        self.held_then_stale()
        code, data = self.run_json("--reject", "acme-held", *APPROVE)
        self.assertEqual((code, data["results"][0]["status"]), (0, "rejected"))
        again = self.proposal("acme-again", [HOLD_ONLY])
        code, data = self.run_json()
        self.assertEqual(self.findings(data, again), ("held", ["hold-rejected-by-human"]))

    def test_reject_refuses_unknown_and_non_held_ids(self):
        self.held_append("acme-held")
        applied = self.proposal("acme-fine", [CREATE], events=(EID2,))
        self.assertEqual(self.findings(self.run_json("--proposal", applied)[1], applied),
                         ("applied", []))
        pending = self.proposal("acme-pending", [dict(CREATE, path="projects/two.md")],
                                events=(self.event(EID3),), status="pending")
        before = snapshot(self.vault)
        for pid, message in (("acme-none", "unknown proposal_id"),
                             ("acme-fine", "no unresolved hold"),
                             ("acme-pending", "no unresolved hold")):
            with self.subTest(pid=pid):
                code, out, err = self.publish("--reject", pid, *APPROVE)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(message, err)
                self.assertEqual(snapshot(self.vault), before)
        self.assertEqual(self.publish("--reject", "acme-held", *APPROVE)[0], 0)
        code, _, err = self.publish("--reject", "acme-held", *APPROVE)  # already rejected
        self.assertEqual(code, 2)
        self.assertIn("no unresolved hold", err)
        self.assertTrue(os.path.exists(self.path(pending)))

    def test_hand_rejection_or_deletion_does_not_lift_a_hold(self):
        for how in ("status", "delete"):
            with self.subTest(how=how):
                self.setUp()
                held = self.held_append("acme-held")
                if how == "status":
                    self.retype(held, status="rejected")
                else:
                    os.remove(self.path(held))
                blocked = self.proposal("acme-blocked", [dict(APPEND, text="- blocked")],
                                        events=(self.event(EID3),))
                copy = self.proposal("acme-copy", [HOLD_ONLY], events=(EID,))
                project = self.read(PROJECT)
                code, data = self.run_json()
                self.assertEqual(self.findings(data, blocked), ("held", ["hold-overlaps-held"]))
                self.assertEqual(self.findings(data, copy), ("held", ["hold-overlaps-held"]))
                self.assertEqual(self.read(PROJECT), project)
                # --reject still finds the hold and lifts it.
                code, data = self.run_json("--reject", "acme-held", *APPROVE)
                self.assertEqual([r["status"] for r in data["results"]], ["rejected"])
                for store in (self.ledger(), self.holds_file()):
                    self.assertNotIn(held, bp.hold_memory(store)[0])

    def test_a_failed_status_write_still_rejects_and_is_not_held_again(self):
        held = self.held_append("acme-held")
        with mock.patch.object(bp, "with_status", lambda text, status: None):
            code, data = self.run_json("--reject", "acme-held", *APPROVE)
        self.assertEqual(data["results"][0]["findings"],
                         [{"rule": "rejected-by-human", "op": None},
                          {"rule": "status-not-updated", "op": None}])
        self.assertEqual(self.status_of(held), "status: held")
        count = len(self.ledger())
        code, data = self.run_json()
        self.assertEqual((code, data["results"], len(self.ledger())), (0, [], count))

    def test_reject_dry_run_writes_nothing(self):
        self.held_append("acme-held")
        before = snapshot(self.vault)
        code, data = self.run_json("--reject", "acme-held", "--dry-run", *APPROVE)
        self.assertEqual((code, data["results"][0]["status"]), (0, "rejected"))
        code, _, err = self.publish("--reject", "acme-held", "--dry-run", *APPROVE)
        self.assertIn("dry run: rejected, 1 receipt(s) recorded (rejected-by-human);"
                      " nothing published", err)
        self.assertEqual(snapshot(self.vault), before)

    def test_reject_usage(self):
        rel = self.held_append("acme-held")
        before = snapshot(self.vault)
        for args in (("--reject", "acme-held"),
                     ("--reject", "acme-held", "--approved-by", "Alex Q"),
                     ("--reject", "Acme Held", *APPROVE),
                     ("--reject", "acme-held", "--proposal", rel, *APPROVE),
                     ("--reject", "acme-held", "--approve", "acme-held", *APPROVE),
                     ("--reject", "acme-held", "--supersede", *APPROVE),
                     ("--reject", "acme-held", "--reconcile", "acme-held", *APPROVE)):
            with self.subTest(args=args):
                self.assertEqual(self.publish(*args)[0], 2)
                self.assertEqual(snapshot(self.vault), before)

    def test_reject_waits_for_the_lock(self):
        self.held_append("acme-held")
        before = snapshot(self.vault)
        fd = os.open(self.path("_meta"), os.O_RDONLY)
        try:
            bp.fcntl.flock(fd, bp.fcntl.LOCK_EX)
            with mock.patch.dict(os.environ, {bp.LOCK_TIMEOUT_ENV: "0"}):
                code, data = self.run_json("--reject", "acme-held", *APPROVE)
        finally:
            os.close(fd)
        self.assertEqual((code, [f["rule"] for f in data["findings"]]), (2, ["busy"]))
        self.assertEqual(snapshot(self.vault), before)


if __name__ == "__main__":
    unittest.main()
