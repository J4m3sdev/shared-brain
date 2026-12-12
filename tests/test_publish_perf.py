"""Slice B: the publisher's cached audits and lock-free previews.

The audit cache must give exactly the findings of an uncached audit while validating
only what changed, so 60 proposals preview and apply in a few seconds; a dry run takes
no lock, so it never waits for a real run or makes one wait. Synthetic data only: the
fixture intake note of test_publish under made-up event ids."""

import json
import os
import subprocess
import sys
import time
import unittest
from collections import Counter
from unittest import mock

import _util  # noqa: F401
import brain_publish as bp
import brain_validate as bv
from test_publish import EID, INTAKE_NAME, NOTE, POSIX, PROJECT, ROOT, snapshot
from test_slice3_fix_round import FixVault

PROPOSALS = 60
LIMIT = 5.0  # seconds each for the preview and the apply; about 1-2 s measured locally, 3.3 s on a slow CI runner, 12+ s before the fix


def event_id(i: int) -> str:
    return "%08x-3b4d-4c5e-8f60-7a8b9c0d1e2f" % (0x2a000000 + i)


class CacheVault(FixVault):
    def many(self, n=PROPOSALS):
        """n auto_apply proposals, each with its own intake note, creating its own note."""
        for i in range(n):
            eid = event_id(i)
            self.write("intake/" + INTAKE_NAME.replace(EID, eid), self.intake.replace(EID, eid))
            self.proposal(f"acme-p{i:03d}", [{
                "op": "create_file", "path": f"projects/note-{i:03d}.md",
                "content": NOTE.replace("Acme launch plan", f"Acme note {i}")}], events=(eid,))

    def timed(self, *args):
        start = time.perf_counter()
        code, data = self.run_json(*args)
        return code, data, time.perf_counter() - start

    def uncached(self):
        with bv.VaultRoot(self.vault) as root:
            return Counter(bp.audit_key(f) for f in bv._validate_vault(root))


class PerformanceTests(CacheVault):
    def test_sixty_proposals_preview_and_apply_quickly(self):
        self.many()
        before = snapshot(self.vault)
        code, preview, preview_time = self.timed("--dry-run")
        self.assertEqual(snapshot(self.vault), before)
        self.assertEqual((code, preview["counts"]["applied"]), (0, PROPOSALS))
        code, applied, apply_time = self.timed()
        self.assertEqual((code, applied["counts"]["applied"]), (0, PROPOSALS))
        self.assertEqual(applied["results"], preview["results"])
        self.assertLess(preview_time, LIMIT, f"dry run took {preview_time:.2f}s")
        self.assertLess(apply_time, LIMIT, f"apply took {apply_time:.2f}s")
        self.assert_valid()

    def test_validation_work_grows_linearly(self):
        """Each proposal re-validates a few files, not the whole vault (twice): about
        two full validations (the cache's first audit and the final check) plus a
        handful of files per proposal."""
        self.many()
        files = len(bv._walk_vault(self.vault).files)
        for args in (("--dry-run",), ()):
            with self.subTest(args=args), mock.patch.object(
                    bv, "_check_vault_file", wraps=bv._check_vault_file) as check:
                code, data = self.run_json(*args)
                self.assertEqual((code, data["counts"]["applied"]), (0, PROPOSALS))
                self.assertLess(check.call_count, 3 * files + 8 * PROPOSALS)
                # An uncached audit per proposal (twice) would be this much work.
                self.assertGreater(2 * PROPOSALS * files, 10 * check.call_count)


class AuditCacheTests(CacheVault):
    def test_cached_audits_equal_uncached_ones(self):
        self.many(3)
        self.write(PROJECT, self.read(PROJECT).decode() + "\nSee [[projects/note-001]].\n")
        with bv.VaultRoot(self.vault) as root:
            cache = bp.AuditCache(root)
            audit = lambda: Counter(bp.audit_key(f) for f in cache.audit())  # noqa: E731
            self.assertEqual(audit(), self.uncached())
            self.assertIn("broken-link", {rule for _, rule, _ in audit()})
            first = cache.checked
            self.assertEqual(audit(), self.uncached())
            self.assertEqual(cache.checked, first)  # nothing changed: nothing validated
            # A write by anyone, a new file a link names, a changed config: all seen.
            self.write("projects/note-001.md", NOTE)
            self.assertEqual(audit(), self.uncached())
            self.assertNotIn("broken-link", {rule for _, rule, _ in audit()})
            source = "intake/" + INTAKE_NAME.replace(EID, event_id(0))
            self.write(source, self.read(source).decode() + "\nchanged\n")
            self.assertEqual(audit(), self.uncached())
            self.assertIn("source-hash-mismatch", {rule for _, rule, _ in audit()})
            config = json.loads(self.read(bv.CONFIG_PATH))
            config["writable_roots"] = ["areas/"]
            self.write(bv.CONFIG_PATH, json.dumps(config))
            self.assertEqual(audit(), self.uncached())
            self.assertTrue(cache.verify())
            # A dry run's simulated bytes count, and so does taking them back.
            root.preview = {"projects/note-001.md": b"no frontmatter\n"}
            self.assertIn("note-frontmatter", {rule for _, rule, _ in audit()})
            root.preview = {}
            self.assertEqual(audit(), self.uncached())

    def test_a_change_by_someone_else_during_a_transaction_fails_the_audit(self):
        rel = self.proposal("acme-one", [{"op": "create_file", "path": "projects/one.md",
                                          "content": NOTE}])
        other = "projects/example-acme-website.md"
        real = bp.load_policy
        calls = []

        def edit_then_load(root):  # runs right after the audit taken before the writes
            calls.append(1)
            if len(calls) == 2:
                self.write(other, self.read(other).decode() + "\nSee [[projects/gone]].\n")
            return real(root)

        with mock.patch.object(bp, "load_policy", edit_then_load):
            code, data = self.run_json()
        self.assertEqual(self.findings(data, rel), ("audit_failed", ["broken-link"]))
        self.assertFalse(os.path.exists(self.path("projects/one.md")))

    def test_a_rolled_back_proposal_leaves_the_cache_right(self):
        self.write("intake/" + INTAKE_NAME.replace(EID, event_id(1)),
                   self.intake.replace(EID, event_id(1)))
        bad = self.proposal("acme-bad", [{"op": "create_file", "path": "projects/new/bad.md",
                                          "content": "No frontmatter here.\n"}])
        good = self.proposal("acme-good", [{"op": "create_file", "path": "projects/new/ok.md",
                                            "content": NOTE}], events=(event_id(1),))
        verified = []
        real = bp.AuditCache.verify

        def verify(cache):
            verified.append(real(cache))
            return verified[-1]

        for args in (("--dry-run",), ()):
            with self.subTest(args=args), mock.patch.object(bp.AuditCache, "verify", verify):
                code, data = self.run_json(*args)
                self.assertEqual(self.findings(data, bad)[0], "audit_failed")
                self.assertEqual(self.findings(data, good), ("applied", []))
                self.assertEqual(data["findings"], [])
        self.assertEqual(verified, [True, True])
        self.assert_valid()

    def test_a_cache_miss_found_at_the_end_is_reported(self):
        self.proposal("acme-one", [{"op": "create_file", "path": "projects/one.md",
                                    "content": NOTE}])
        with mock.patch.object(bp.AuditCache, "verify", lambda cache: False):
            code, data = self.run_json()
        self.assertEqual(code, 2)
        self.assertEqual([f["rule"] for f in data["findings"]], ["audit-mismatch"])
        self.assertEqual(data["results"][0]["status"], "applied")

    def findings(self, data, rel):
        result = next(r for r in data["results"] if r["path"] == rel)
        return result["status"], [f["rule"] for f in result["findings"]]


@unittest.skipUnless(POSIX and bp.fcntl is not None, "needs fcntl.flock")
class PreviewLockTests(CacheVault):
    def hold_lock(self):
        fd = os.open(self.path("_meta"), os.O_RDONLY)
        self.addCleanup(os.close, fd)
        bp.fcntl.flock(fd, bp.fcntl.LOCK_EX)

    def test_a_preview_does_not_wait_for_a_writer(self):
        self.many(3)
        self.hold_lock()  # another publisher is applying
        before = snapshot(self.vault)
        with mock.patch.dict(os.environ, {bp.LOCK_TIMEOUT_ENV: "0"}):
            code, data = self.run_json("--dry-run")
            self.assertEqual((code, data["counts"]["applied"], data["findings"]), (0, 3, []))
            code, data = self.run_json()  # a real run still waits, and gives up
            self.assertEqual((code, [f["rule"] for f in data["findings"]]), (2, ["busy"]))
        self.assertEqual(snapshot(self.vault), before)

    def test_previews_run_side_by_side_while_a_writer_holds_the_lock(self):
        self.many(3)
        self.hold_lock()
        env = dict(os.environ, **{bp.LOCK_TIMEOUT_ENV: "0"})
        command = [sys.executable, str(ROOT / "tools" / "brain_publish.py"), "--vault",
                   self.vault, "--dry-run", "--json"]
        procs = [subprocess.Popen(command, env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) for _ in range(2)]
        for proc in procs:
            out, err = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0, err.decode())
            self.assertEqual(json.loads(out)["counts"]["applied"], 3)

    def test_a_preview_never_makes_a_writer_wait(self):
        """A real run and a second preview, both started while a preview is mid-run,
        finish at once (no wait allowed) and the preview still completes (its proposals
        were applied under it meanwhile, so it reports them stale)."""
        self.many(2)
        inner = []
        real = bp.Publisher.process

        def process(publisher, item):
            if publisher.dry_run and not inner:
                inner.append(None)
                with mock.patch.dict(os.environ, {bp.LOCK_TIMEOUT_ENV: "0"}):
                    inner[:] = [self.run_json("--dry-run"), self.run_json()]
            return real(publisher, item)

        with mock.patch.object(bp.Publisher, "process", process):
            code, data = self.run_json("--dry-run")
        (pcode, pdata), (rcode, rdata) = inner
        self.assertEqual((pcode, pdata["findings"], pdata["counts"]["applied"]), (0, [], 2))
        self.assertEqual((rcode, rdata["findings"], rdata["counts"]["applied"]), (0, [], 2))
        self.assertEqual(data["findings"], [])
        self.assertIn(code, (0, 1))


if __name__ == "__main__":
    unittest.main()
