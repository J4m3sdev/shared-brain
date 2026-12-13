"""Issue #5 (post-v1 edge-case hardening), the publisher items: a legacy redacted ledger
record binds to its proposal (item 4), a held proposal whose file name date changed is
held again (item 5), and an unbound applied record or file is reported and never applied
twice (item 6).

Synthetic data only: the fixture intake notes and proposals of test_publish; private
values are built at runtime."""

import json
import os
import unittest
from pathlib import Path

import _util  # noqa: F401
import brain_publish as bp
from test_holds_reconcile import APPROVE, HoldVault
from test_publish import APPEND, EID, PROJECT
from test_slice4_fix_round import MAC

ONE = APPEND["text"]


class LegacyRecordTests(HoldVault):
    def legacy(self):
        """A proposal with a private file name, applied, its applied record rewritten in
        the shape older publishers wrote (proposal_path null, no proposal_ref)."""
        rel = self.proposal("acme-" + MAC, [APPEND])
        code, data = self.run_json()
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))
        records = self.ledger()
        self.assertEqual(records[-1]["proposal_path"], None)
        records[-1].pop("proposal_ref")
        Path(self.path(bp.LEDGER)).write_text("".join(
            json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in records),
            "utf-8")
        return rel

    def test_item4_a_legacy_redacted_applied_record_binds_to_its_file(self):
        self.legacy()
        project = self.read(PROJECT)
        code, data = self.run_json()  # recognized as applied: nothing to report or do
        self.assertEqual((code, data["results"], data["findings"]), (0, [], []))
        again = self.proposal("acme-again", [APPEND])
        code, data = self.run_json()
        self.assertEqual(self.findings(data, again), ("skipped_duplicate", ["events-applied"]))
        self.assertEqual(self.read(PROJECT), project)
        self.assertEqual(self.read(PROJECT).decode().count(ONE), 1)

    def test_item4_a_legacy_record_whose_file_changed_stays_an_integrity_hold(self):
        rel = self.legacy()
        self.write(rel, self.read(rel).decode() + "\nEdited.\n")
        again = self.proposal("acme-again", [APPEND])
        code, data = self.run_json()
        self.assertEqual(self.findings(data, again), ("held", ["hold-unrecorded-applied"]))
        self.assertEqual(self.read(PROJECT).decode().count(ONE), 1)


class RenamedDateTests(HoldVault):
    def test_item5_a_held_file_renamed_to_another_date_is_held_again(self):
        # The pending case: test_holds_reconcile.ScopedHoldTests.
        # test_the_same_proposal_id_with_a_changed_file_name_date_is_held. Here the held
        # file keeps its bytes and status: held and only its name's date changes.
        rel = self.held_append("acme-held")
        moved = rel.replace("2026-01-16", "2026-01-17")
        os.rename(self.path(rel), self.path(moved))
        project = self.read(PROJECT)
        # Not already reviewed: the approval of the old name does not carry over.
        code, _, err = self.publish("--proposal", moved, "--approve", "acme-held", *APPROVE)
        self.assertEqual(code, 2)
        self.assertIn("changed since it was held", err)
        self.assertEqual(self.read(PROJECT), project)
        for args in (("--dry-run",), ()):
            code, data = self.run_json(*args)
            self.assertEqual((code, self.findings(data, moved)[0]), (0, "held"))
        self.assertEqual((self.ledger()[-1]["proposal_path"], self.ledger()[-1]["status"]),
                         (moved, "held"))
        self.assertEqual(self.read(PROJECT), project)
        # Held again under its new name, it is a new review: now it can be approved.
        code, data = self.run_json("--proposal", moved, "--approve", "acme-held", *APPROVE)
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))


class UnboundAppliedTests(HoldVault):
    def test_item6_an_applied_file_without_a_record_is_reported_every_run(self):
        rel = self.proposal("acme-first", [dict(APPEND, text="- first")], status="applied")
        copy = self.proposal("acme-copy", [dict(APPEND, text="- first")])
        project = self.read(PROJECT)
        for run in range(2):
            code, out, err = self.publish()
            self.assertEqual(code, 0)
            self.assertIn(f"{rel}: held (1 op(s)) [hold-unrecorded-applied]", out)
            if run == 0:  # then it waits, held, and is not repeated
                self.assertIn(f"{copy}: held (1 op(s)) [hold-unrecorded-applied]", out)
            self.assertEqual(self.status_of(copy), "status: held")
            self.assertEqual(self.read(PROJECT), project)
            self.assertNotIn(rel, [r["proposal_path"] for r in self.ledger()])  # reported only
            self.assertEqual(self.status_of(rel), "status: applied")
        code, _, err = self.publish("--proposal", copy, "--approve", "acme-copy", *APPROVE)
        self.assertEqual(code, 2)
        self.assertIn("integrity hold", err)
        self.assertEqual(self.read(PROJECT), project)

    def test_item6_an_applied_record_without_its_file_is_never_applied_twice(self):
        rel = self.proposal("acme-one", [APPEND])
        self.assertEqual(self.findings(self.run_json()[1], rel), ("applied", []))
        os.remove(self.path(rel))
        again = self.proposal("acme-one", [APPEND])  # the same proposal, re-emitted
        self.assertEqual(again, rel)
        for args in (("--dry-run",), ()):
            code, data = self.run_json(*args)
            self.assertEqual(self.findings(data, again), ("held", ["hold-unrecorded-applied"]))
        self.assertEqual(self.read(PROJECT).decode().count(ONE), 1)
        self.assertEqual(bp.REVIEWABLE_HOLDS & bp.INTEGRITY_HOLDS, set())
        self.assertIn(EID, {e["event_id"] for e in self.ledger()[0]["events"]})


if __name__ == "__main__":
    unittest.main()
