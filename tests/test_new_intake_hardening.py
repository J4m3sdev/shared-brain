"""PR #2 fix round F3: brain_new_intake.py never echoes, opens the vault once, compares an
existing leaf safely, serializes writers with a lock and publishes atomically."""

import errno
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import _util  # noqa: F401
import brain_new_intake as ni
import brain_validate as bv
from test_audit_c1 import INTAKE, INTAKE_NAME, SCHEMAS
from test_new_intake import EID, NAME, Base, run

TOOLS = str(Path(__file__).resolve().parent.parent / "tools")
MARK = "zqxmarker"
POSIX = os.name != "nt"


def outputs(*argv):
    """(code, combined output) for text and json runs."""
    results = []
    for fmt in ("text", "json"):
        code, out, err = run(*argv, "--format", fmt)
        results.append((fmt, code, out + err))
    return results


class NoEchoTests(Base):
    def assert_no_echo(self, args, secret, rule, code=1):
        before = self.listing()
        for fmt, got, text in outputs(*args):
            with self.subTest(fmt=fmt):
                self.assertEqual(got, code, text)
                self.assertNotIn(secret, text)
                if rule:
                    self.assertIn(rule, text)
        self.assertEqual(self.listing(), before)

    def test_slug_is_privacy_scanned_ignoring_case(self):
        aws = ("AK" + "IA" + "ABCDEFGHIJKLMNOP").lower()
        api = "s" + "k-" + "a1b2" * 6
        for slug, rule in ((aws, "privacy-aws-access-key"), (api, "privacy-api-key")):
            with self.subTest(rule=rule):
                self.assert_no_echo(self.args(agent=slug), slug, rule)
                self.assert_no_echo(self.args(agent=slug) + ["--dry-run"], slug, rule)

    @unittest.skipUnless(POSIX, "symlinks behave differently on Windows")
    def test_vault_path_is_never_shown(self):
        link = os.path.join(self.base, "vlink-" + MARK)
        os.symlink(self.vault, link)
        for fmt, code, text in outputs(*self.args(vault=link)):
            with self.subTest(fmt=fmt):
                self.assertEqual(code, 1)
                self.assertIn("symlink", text)
                self.assertNotIn(MARK, text)
        found = json.loads(run(*self.args(vault=link), "--format", "json")[1])["findings"]
        self.assertEqual([f["path"] for f in found], ["vault"])
        bare = os.path.join(self.base, "bare-" + MARK)
        os.mkdir(bare)
        self.assert_no_echo(self.args(vault=bare), MARK, "intake-missing")
        self.assert_no_echo(self.args(vault=bare + "-missing"), MARK, None, code=2)

    def test_flag_values_are_never_shown(self):
        for over in ({"date": MARK}, {"event-id": MARK}, {"agent": MARK.upper()},
                     {"date": "2026-02-30"}):
            with self.subTest(over=over):
                self.assert_no_echo(self.args(**over), next(iter(over.values())),
                                    None)

    def test_argparse_errors_name_the_option_only(self):
        for extra in (["--format", MARK], ["--" + MARK, "1"], [MARK], ["--date"]):
            with self.subTest(extra=extra):
                code, out, err = run(*self.args(), *extra)
                self.assertEqual(code, 2)
                self.assertNotIn(MARK, out + err)
                self.assertIn("see --help", err)
        code, _, err = run(*self.args(), "--format", MARK)
        self.assertIn("--format", err)
        code, _, err = run("--vault", self.vault)
        self.assertEqual(code, 2)
        self.assertIn("--agent", err)


@unittest.skipUnless(POSIX and bv.DIR_FD_WALK, "needs O_NOFOLLOW and dir_fd")
class OpenOnceTests(Base):
    def test_root_swapped_for_a_symlink_after_the_check(self):
        real = self.vault + "-real"
        check = bv.vault_root_symlink

        def swap(path):
            result = check(path)
            os.rename(self.vault, real)
            os.symlink(real, self.vault)
            return result

        with mock.patch.object(ni.bv, "vault_root_symlink", side_effect=swap):
            code, out, _ = run(*self.args())
        self.assertEqual(code, 1)
        self.assertIn("vault:1: [symlink]", out)
        self.assertNotIn(NAME, os.listdir(os.path.join(real, "intake")))

    def test_validate_vault_refuses_a_symlinked_root(self):
        link = os.path.join(self.base, "vlink")
        os.symlink(self.vault, link)
        self.assertEqual([(f.path, f.rule) for f in bv.validate_vault(link)],
                         [(".", "symlink")])
        self.assertEqual(bv.validate_vault(self.vault), [])


@unittest.skipUnless(POSIX and bv.DIR_FD_WALK, "needs O_NOFOLLOW and dir_fd")
class SafeCompareTests(Base):
    def setUp(self):
        super().setUp()
        self.final = os.path.join(self.intake, NAME)
        note = json.loads(run(*self.args(), "--dry-run", "--format", "json")[1])["note"]
        self.data = note.encode("utf-8")

    def assert_exists(self):
        code, out, err = run(*self.args())
        self.assertEqual(code, 1, out + err)
        self.assertIn("[exists]", out)
        self.assertNotIn("Traceback", err)
        self.assertFalse([n for n in self.listing() if n.startswith(ni.TMP_PREFIX)])

    def test_directory(self):
        os.mkdir(self.final)
        self.assert_exists()
        self.assertTrue(os.path.isdir(self.final))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs named pipes")
    def test_fifo(self):
        os.mkfifo(self.final)
        self.assert_exists()

    def test_symlink_to_identical_file(self):
        target = os.path.join(self.base, "copy.md")
        Path(target).write_bytes(self.data)
        os.symlink(target, self.final)
        self.assert_exists()
        self.assertTrue(os.path.islink(self.final))

    def test_symlink_loop(self):
        os.symlink(NAME, self.final)
        self.assert_exists()

    def test_oversized_file(self):
        Path(self.final).write_bytes(self.data + b"x" * (bv.MAX_FILE_BYTES + 10))
        self.assert_exists()
        self.assertGreater(os.path.getsize(self.final), bv.MAX_FILE_BYTES)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root can read anything")
    def test_unreadable_file(self):
        Path(self.final).write_bytes(self.data)
        os.chmod(self.final, 0)
        self.addCleanup(os.chmod, self.final, 0o644)
        self.assert_exists()

    def test_identical_regular_file_is_ok(self):
        Path(self.final).write_bytes(self.data)
        self.assertEqual(run(*self.args())[0], 0)


WRITER = """
import os, sys, time
sys.path.insert(0, {tools!r})
import brain_new_intake
while not os.path.exists({barrier!r}):
    time.sleep(0.001)
sys.exit(brain_new_intake.main(sys.argv[1:]))
"""

HOLDER = """
import fcntl, os, sys, time
fd = os.open({intake!r}, os.O_RDONLY)
fcntl.flock(fd, fcntl.LOCK_EX)
print("locked", flush=True)
time.sleep(60)
"""


@unittest.skipUnless(POSIX and ni.fcntl is not None, "needs fcntl.flock")
class LockTests(Base):
    def test_concurrent_writers_with_one_event_id(self):
        barrier = os.path.join(self.base, "go")
        script = WRITER.format(tools=TOOLS, barrier=barrier)
        procs = []
        for i in range(10):
            args = self.args(agent=f"agent{i}", date=f"2026-02-{i + 1:02d}",
                             source=f"Session {i}")
            procs.append(subprocess.Popen([sys.executable, "-B", "-c", script, *args],
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        Path(barrier).write_text("", encoding="utf-8")
        codes = sorted(p.wait(timeout=60) for p in procs)
        for p in procs:
            p.stdout.close()
            p.stderr.close()
        self.assertEqual(codes, [0] + [1] * 9)
        notes = [n for n in self.listing() if EID in n]
        self.assertEqual(len(notes), 1)
        self.assertFalse([n for n in self.listing() if n.startswith(ni.TMP_PREFIX)])

    def test_lock_held_elsewhere_gives_busy(self):
        holder = subprocess.Popen([sys.executable, "-c", HOLDER.format(intake=self.intake)],
                                  stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "locked")
        start = time.monotonic()
        with mock.patch.dict(os.environ, {ni.LOCK_TIMEOUT_ENV: "0.3"}):
            code, out, _ = run(*self.args())
        self.assertEqual(code, 1)
        self.assertIn("[busy]", out)
        self.assertLess(time.monotonic() - start, 5)
        self.assertNotIn(NAME, self.listing())


@unittest.skipUnless(POSIX and bv.DIR_FD_WALK, "needs O_NOFOLLOW and dir_fd")
class AtomicPublishTests(Base):
    def leftovers(self):
        return [n for n in self.listing() if n == NAME or n.startswith(ni.TMP_PREFIX)]

    def test_failed_write_leaves_nothing(self):
        real_write = os.write
        final = os.path.join(self.intake, NAME)

        def half_write(fd, data):
            self.assertFalse(os.path.exists(final))  # never visible while incomplete
            real_write(fd, bytes(data[: len(data) // 2]))
            raise OSError(errno.EIO, "simulated")

        with mock.patch.object(os, "write", side_effect=half_write):
            code, out, _ = run(*self.args())
        self.assertEqual(code, 1)
        self.assertIn("[file-error]", out)
        self.assertEqual(self.leftovers(), [])
        with mock.patch.object(os, "fsync", side_effect=OSError(errno.EIO, "simulated")):
            self.assertEqual(run(*self.args())[0], 1)
        self.assertEqual(self.leftovers(), [])

    def test_interrupt_exits_130_and_cleans_up(self):
        with mock.patch.object(os, "write", side_effect=KeyboardInterrupt):
            code, _, err = run(*self.args())
        self.assertEqual(code, ni.EXIT_INTERRUPTED)
        self.assertIn("interrupted", err)
        self.assertEqual(self.leftovers(), [])

    def test_crash_leftover_is_only_a_layout_warning(self):
        Path(self.intake, ni.TMP_PREFIX + "0123456789abcdef").write_text("---\nsour",
                                                                       encoding="utf-8")
        found = bv.validate_vault(self.vault)
        self.assertEqual({(f.rule, f.severity) for f in found}, {("intake-layout", "warning")})
        self.assertEqual(run(*self.args())[0], 0)

    def test_link_unsupported_falls_back(self):
        with mock.patch.object(os, "link", side_effect=OSError(errno.EPERM, "no links")):
            self.assertEqual(run(*self.args())[0], 0)
            self.assertEqual(run(*self.args())[0], 0)  # identical retry
            self.assertEqual(run(*self.args(source="Other"))[0], 1)
        self.assertEqual(self.leftovers(), [NAME])
        self.assert_valid_vault()

    def test_fallback_write_failure_removes_only_its_own_file(self):
        with mock.patch.object(os, "link", side_effect=OSError(errno.ENOTSUP, "no links")), \
                mock.patch.object(os, "fsync", side_effect=OSError(errno.EIO, "simulated")):
            self.assertEqual(run(*self.args())[0], 1)
        self.assertEqual(self.leftovers(), [])


class ExtrasTests(Base):
    def test_slug_length_bounds_the_filename(self):
        code, out, _ = run(*self.args(agent="a" * 205), "--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("[intake-filename]", out)
        code, out, _ = run(*self.args(agent="a" * 204), "--dry-run")
        self.assertEqual(code, 0)
        path = out.split("\n", 1)[0]
        self.assertEqual(len(path.encode()), len("intake/") + 255)
        self.assertTrue(path.endswith("a.md"))

    def test_preview_escapes_control_characters(self):
        body = "- Colour \x1b[31mred\x1b[0m stays text. (reported_claim, chat)\n- Second line."
        code, out, _ = run(*self.args(body=body), "--dry-run")
        self.assertEqual(code, 0)
        self.assertNotIn("\x1b", out)
        self.assertIn("\\u001b[31mred", out)
        self.assertIn("\n- Second line.", out)

    def test_unicode_whitespace_only_values_fail(self):
        for key in ("source", "scope"):
            with self.subTest(key=key):
                code, out, _ = run(*self.args(**{key: "\u00a0\u2003"}))
                self.assertEqual(code, 1)
                self.assertIn("[intake-schema]", out)
        text = INTAKE.replace('source: "', 'source: "\u00a0\u00a0" #', 1)
        data, _, _ = bv.parse_frontmatter(text)
        self.assertEqual(data["source"].strip(), "")
        found = bv.validate_intake_file(INTAKE_NAME, text, SCHEMAS["intake"])
        self.assertEqual([(f.rule, f.line) for f in found], [("intake-schema", 2)])


if __name__ == "__main__":
    unittest.main()
