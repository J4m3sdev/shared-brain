"""Slice C, P1-A: a human's --reject is a durable tombstone on the rejected proposal's
source events. Any later proposal citing one of them (any proposal_id, file, mode or
version) is held with the reviewable hold-rejected-by-human, and only --approve of that
proposal clears it, for exactly the events it applies.

Synthetic data only: the fixture intake notes and proposals of test_publish."""

import json
import os
import unittest
from pathlib import Path

import _util  # noqa: F401
import brain_publish as bp
from test_holds_reconcile import APPROVE, CREATE, EID3, EID4, HOLD_ONLY, HoldVault
from test_publish import APPEND, EID, INTAKE_NAME, PROJECT

TOMBSTONE = ["hold-rejected-by-human"]


class RejectionTombstoneTests(HoldVault):
    def event(self, eid):
        self.write("intake/" + INTAKE_NAME.replace(EID, eid), self.intake.replace(EID, eid))
        return eid

    def rejected(self, events=(EID,)):
        """acme-held is held (mode only) and then rejected by a human."""
        held = self.proposal("acme-held", [HOLD_ONLY], mode="review_hold", events=events)
        code, data = self.run_json()
        self.assertEqual(self.findings(data, held), ("held", ["hold-mode"]))
        code, data = self.run_json("--reject", "acme-held", *APPROVE)
        self.assertEqual((code, data["results"][0]["status"]), (0, "rejected"))
        self.assertEqual(self.status_of(held), "status: rejected")
        return held

    def test_the_hold_kind_is_reviewable(self):
        self.assertIn("hold-rejected-by-human", bp.REVIEWABLE_HOLDS)
        self.assertEqual(bp._unapprovable([("hold-rejected-by-human", None)]), [])

    def test_a_reemitted_proposal_with_a_new_id_is_held_not_applied(self):
        self.rejected()
        project = self.read(PROJECT)
        again = self.proposal("acme-again", [HOLD_ONLY])  # auto_apply, same events
        code, data = self.run_json("--dry-run")
        self.assertEqual((code, self.findings(data, again)), (0, ("held", TOMBSTONE)))
        code, data = self.run_json()
        self.assertEqual((code, self.findings(data, again)), (0, ("held", TOMBSTONE)))
        self.assertEqual(self.read(PROJECT), project)
        self.assertEqual(self.status_of(again), "status: held")
        self.assertEqual(self.ledger()[-1]["rules"], TOMBSTONE)
        # Running again changes nothing: auto_apply never clears it.
        count = len(self.ledger())
        code, data = self.run_json()
        self.assertEqual((code, data["results"], len(self.ledger())), (0, [], count))
        self.assertEqual(self.read(PROJECT), project)
        self.assert_valid()

    def test_only_an_explicit_approval_clears_it_and_then_it_applies(self):
        self.rejected()
        again = self.proposal("acme-again", [HOLD_ONLY])
        self.assertEqual(self.findings(self.run_json()[1], again), ("held", TOMBSTONE))
        project = self.read(PROJECT)
        code, data = self.run_json("--proposal", again, "--approve", "acme-again", *APPROVE)
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))
        self.assertNotEqual(self.read(PROJECT), project)
        for store in (self.ledger(), self.holds_file()):
            self.assertEqual(bp.rejected_events(store), set())
        # The events are applied now: a further copy is a duplicate, never applied twice.
        third = self.proposal("acme-third", [dict(APPEND, text="- third")])
        self.assertEqual(self.findings(self.run_json()[1], third),
                         ("skipped_duplicate", ["events-applied"]))
        self.assert_valid()

    def test_a_new_version_or_a_stale_outcome_does_not_clear_it(self):
        self.rejected()
        again = self.proposal("acme-again", [HOLD_ONLY])
        self.assertEqual(self.findings(self.run_json()[1], again), ("held", TOMBSTONE))
        # The rejected file itself, set back to pending by hand, is held too.
        held = "intake/proposals/2026-01-16-acme-held.md"
        self.retype(held, status="pending")
        status, rules = self.findings(self.run_json()[1], held)
        self.assertEqual(status, "held")
        self.assertIn("hold-rejected-by-human", rules)
        # The held copy goes stale (its target moved on), then is re-emitted again.
        self.write(PROJECT, self.read(PROJECT).decode() + "\nMoved on.\n")
        code, data = self.run_json()
        self.assertEqual(self.findings(data, again), ("stale_hash", ["expected-hash-mismatch"]))
        fresh = self.proposal("acme-fresh", [HOLD_ONLY])
        self.assertEqual(self.findings(self.run_json()[1], fresh), ("held", TOMBSTONE))

    def test_deleting_or_editing_the_rejected_file_does_not_lift_it(self):
        for how in ("delete", "edit", "ledger-line", "holds-line"):
            with self.subTest(how=how):
                self.setUp()
                held = self.rejected()
                if how == "delete":
                    os.remove(self.path(held))
                elif how == "edit":
                    self.retype(held, pid="acme-renamed", status="pending", mode="auto_apply")
                    os.remove(self.path(held))
                else:  # drop the rejection from one of the two stores
                    rel = bp.LEDGER if how == "ledger-line" else bp.HOLDS
                    lines = Path(self.path(rel)).read_text("utf-8").splitlines(True)
                    kept = [line for line in lines if '"status":"rejected"' not in line]
                    self.assertEqual(len(kept), len(lines) - 1)
                    Path(self.path(rel)).write_text("".join(kept), "utf-8")
                project = self.read(PROJECT)
                again = self.proposal("acme-again", [HOLD_ONLY])
                code, data = self.run_json()
                self.assertEqual(self.findings(data, again), ("held", TOMBSTONE))
                self.assertEqual(self.read(PROJECT), project)

    def test_a_proposal_sharing_only_some_events_is_held(self):
        self.rejected()
        self.event(EID3)
        project = self.read(PROJECT)
        some = self.proposal("acme-some", [dict(APPEND, text="- some")], events=(EID3, EID))
        code, data = self.run_json()
        self.assertEqual(self.findings(data, some), ("held", TOMBSTONE))
        self.assertEqual(self.read(PROJECT), project)
        # A proposal with none of the rejected events applies.
        free = self.proposal("acme-free", [CREATE], events=(self.event(EID4),))
        self.assertEqual(self.findings(self.run_json("--proposal", free)[1], free),
                         ("applied", []))

    def test_an_approval_resolves_exactly_the_events_it_applies(self):
        self.event(EID3)
        self.rejected(events=(EID, EID3))
        one = self.proposal("acme-one", [HOLD_ONLY])
        self.assertEqual(self.findings(self.run_json()[1], one), ("held", TOMBSTONE))
        code, data = self.run_json("--proposal", one, "--approve", "acme-one", *APPROVE)
        self.assertEqual((code, data["results"][0]["status"]), (0, "applied"))
        self.assertEqual(bp.rejected_events(self.ledger()), {EID3})
        rest = self.proposal("acme-rest", [dict(APPEND, text="- rest")], events=(EID3,))
        self.assertEqual(self.findings(self.run_json()[1], rest), ("held", TOMBSTONE))

    def test_the_tombstone_comes_from_receipts_in_order(self):
        rejected = {"status": "rejected", "rules": ["rejected-by-human"], "approved_by": "alex",
                    "events": [{"event_id": EID}]}
        applied = {"status": "applied", "rules": [], "events": [{"event_id": EID}]}
        approved = dict(applied, approved_by="alex")
        hand = dict(rejected, rules=["source-hash-mismatch"])
        self.assertEqual(bp.rejected_events([rejected]), {EID})
        self.assertEqual(bp.rejected_events([rejected, applied]), {EID})  # not approved
        self.assertEqual(bp.rejected_events([rejected, approved]), set())
        self.assertEqual(bp.rejected_events([approved, rejected]), {EID})
        self.assertEqual(bp.rejected_events([rejected, approved], trusted=set()), {EID})
        self.assertEqual(bp.rejected_events([rejected, approved], trusted={1}), set())
        self.assertEqual(bp.rejected_events([hand]), set())  # not a human's --reject

    def test_receipts_tell_the_curator(self):
        self.rejected()
        header = bp.RECEIPTS_HEADER
        self.assertIn("rejected-by-human", header)
        self.assertIn("hold-rejected-by-human", header)
        template = Path(__file__).resolve().parent.parent / "vault-template" / bp.RECEIPTS
        self.assertTrue(template.read_text("utf-8").startswith(header))
        self.assertIn("| rejected | acme-held |", self.read(bp.RECEIPTS).decode())
        self.assertEqual(json.loads(json.dumps(self.ledger()[-1]))["rules"],
                         ["rejected-by-human"])


if __name__ == "__main__":
    unittest.main()
