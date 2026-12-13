"""Slice C, P2: the path-case check folds Unicode normalization (P2-1), the uncached
audit cross-check runs on every early return after a commit (P2-2), and --reject's
documented behavior: a dry run takes no lock, and running it again repairs a hold memory
write that failed (P2-4).

Synthetic data only: the fixture intake notes and proposals of test_publish."""

import errno
import os
import unicodedata
import unittest
from unittest import mock

import _util  # noqa: F401
import brain_publish as bp
from test_holds_reconcile import APPROVE, CREATE, HoldVault
from test_publish import EID, snapshot

CAFE = "projects/café.md"


class PathCaseTests(HoldVault):
    def test_nfc_and_nfd_spellings_of_one_target_collide(self):
        nfd = unicodedata.normalize("NFD", CAFE)
        self.assertNotEqual(nfd, CAFE)
        ops = [dict(CREATE, path=CAFE), dict(CREATE, path=nfd)]
        self.assertIn(("path-case", 1), bp._own_rules(ops))
        self.assertNotIn(("path-case", 0), bp._own_rules(ops))
        self.assertEqual(bp._own_rules([dict(CREATE, path=CAFE)] * 2), [])  # one spelling
        rel = self.proposal("acme-cafe", ops)
        code, data = self.run_json()
        self.assertEqual((code, data["results"][0]["status"]), (1, "invalid"))
        self.assertIn({"rule": "path-case", "op": 1}, data["results"][0]["findings"])
        self.assertFalse(os.path.exists(self.path(CAFE)))
        self.assertEqual(self.status_of(rel), "status: rejected")


class EarlyReturnVerifyTests(HoldVault):
    def stop(self, how):
        """A context that makes the run stop early right after (or during) a commit."""
        if how == "ledger-write-failed":
            real = bp.append_ledger

            def append(root, record, rel=bp.LEDGER):
                if record["status"] == "applied":
                    raise OSError(errno.EIO, "injected")
                return real(root, record, rel)
            return mock.patch.object(bp, "append_ledger", append)

        def commit(publisher, item, approved):
            publisher.committed = True
            raise bp.RollbackFailed([("projects/one.md", "rollback-failed")])
        return mock.patch.object(bp.Publisher, "commit", commit)

    def test_the_cross_check_runs_and_fails_the_run_on_an_early_return(self):
        for how, rule in (("ledger-write-failed", "ledger-write-failed"),
                          ("rollback-failed", "rollback-failed")):
            for verdict in (True, False):
                with self.subTest(how=how, verdict=verdict):
                    self.setUp()
                    self.proposal("acme-one", [dict(CREATE, path="projects/one.md")])
                    calls = []

                    def verify(cache, verdict=verdict, calls=calls):
                        calls.append(cache)
                        return verdict
                    with self.stop(how), mock.patch.object(bp.AuditCache, "verify", verify):
                        code, data = self.run_json()
                    rules = [f["rule"] for f in data["findings"]]
                    self.assertEqual(code, 2)
                    self.assertEqual(len(calls), 1)
                    self.assertIn(rule, rules)
                    self.assertEqual("audit-mismatch" in rules, not verdict)

    def test_no_commit_no_cross_check(self):
        self.proposal("acme-held", [dict(CREATE, path="projects/one.md")], mode="review_hold")
        with mock.patch.object(bp.AuditCache, "verify", lambda cache: False):
            code, data = self.run_json()
        self.assertEqual((code, data["findings"]), (0, []))


class RejectDocTests(HoldVault):
    def held(self):
        rel = self.proposal("acme-held", [dict(CREATE, path="projects/one.md")],
                            mode="review_hold")
        self.assertEqual(self.findings(self.run_json()[1], rel)[0], "held")
        return rel

    def test_reject_dry_run_takes_no_lock(self):
        self.held()
        before = snapshot(self.vault)
        fd = os.open(self.path("_meta"), os.O_RDONLY)
        try:
            bp.fcntl.flock(fd, bp.fcntl.LOCK_EX)
            with mock.patch.dict(os.environ, {bp.LOCK_TIMEOUT_ENV: "0"}):
                code, data = self.run_json("--reject", "acme-held", "--dry-run", *APPROVE)
        finally:
            os.close(fd)
        self.assertEqual((code, data["findings"]), (0, []))
        self.assertEqual(data["results"][0]["status"], "rejected")
        self.assertEqual(snapshot(self.vault), before)

    def test_running_reject_again_repairs_a_failed_hold_memory_write(self):
        rel = self.held()
        real = bp.append_ledger

        def append(root, record, where=bp.LEDGER):
            if where == bp.HOLDS:
                raise OSError(errno.EIO, "injected")
            return real(root, record, where)
        with mock.patch.object(bp, "append_ledger", append):
            code, data = self.run_json("--reject", "acme-held", *APPROVE)
        self.assertEqual(code, 2)
        self.assertEqual([f["rule"] for f in data["findings"]], ["holds-write-failed"])
        self.assertEqual(bp.hold_memory(self.ledger())[0], {})
        self.assertIn(rel, bp.hold_memory(self.holds_file())[0])  # half done
        code, data = self.run_json("--reject", "acme-held", *APPROVE)
        self.assertEqual((code, data["findings"]), (0, []))
        self.assertEqual([r["status"] for r in data["results"]], ["rejected"])
        for store in (self.ledger(), self.holds_file()):
            self.assertEqual(bp.hold_memory(store)[0], {})
            self.assertEqual(bp.rejected_events(store), {EID})
        self.assertEqual(self.status_of(rel), "status: rejected")
        code, _, err = self.publish("--reject", "acme-held", *APPROVE)  # nothing left
        self.assertEqual(code, 2)
        self.assertIn("no unresolved hold", err)


if __name__ == "__main__":
    unittest.main()
