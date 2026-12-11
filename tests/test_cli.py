import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _util  # noqa: F401
from brain_validate import main

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "brain_validate.py"
TEMPLATE = str(ROOT / "vault-template")
FIX = Path(__file__).parent / "fixtures"
U1 = "0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f"
PROPOSAL = (FIX / "proposals" / "2026-01-15-acme-website-status.md").read_text(encoding="utf-8")


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


def vault_with(files, config=True):
    """A temporary vault holding files, plus the template config unless config is False
    (every vault but an examples folder needs one)."""
    tmp = tempfile.TemporaryDirectory()
    if config:
        rel = "_meta/publisher-config.json"
        files = {rel: (Path(TEMPLATE) / rel).read_text(encoding="utf-8"), **files}
    for rel, text in files.items():
        path = Path(tmp.name, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp


class CliTests(unittest.TestCase):
    def test_template_ok(self):
        self.assertEqual(run(TEMPLATE, "--strict")[:2], (0, ""))

    def test_findings_text_sorted_and_deterministic(self):
        with vault_with({"b.md": "[[nope]]\n", "a.md": "ok\n[[gone]]\n[[also-gone]]\n"}) as root:
            first = run(root)
            self.assertEqual(first, run(root))
        code, out, err = first
        self.assertEqual(code, 1)
        lines = out.splitlines()
        self.assertEqual(len(lines), 3)
        def location(line):
            path, number = line.split(": ", 1)[0].rsplit(":", 1)
            return path, int(number)

        self.assertEqual(lines, sorted(lines, key=location))
        self.assertTrue(lines[0].endswith(
            "a.md:2: [broken-link] wiki link #1 on this line does not resolve to a vault file"
        ))
        self.assertIn("3 error(s), 0 warning(s)", err)

    def test_warnings_only_with_strict(self):
        examples = {"intake/proposals/2026-01-15-acme-website-status.md": PROPOSAL,
                    ".brain-examples": ""}
        with vault_with(examples, config=False) as root:
            code, out, _ = run(root)
            self.assertEqual(code, 0)
            self.assertIn("[source-event-missing] warning:", out)
            self.assertEqual(run(root, "--strict")[0], 1)

    def test_json_output(self):
        with vault_with({"a.md": "[[gone]]\n"}) as root:
            code, out, _ = run(root, "--format", "json")
        data = json.loads(out)
        self.assertEqual(code, 1)
        self.assertEqual((data["ok"], data["errors"], data["warnings"]), (False, 1, 0))
        self.assertEqual(data["findings"][0]["rule"], "broken-link")
        self.assertEqual(json.loads(run(TEMPLATE, "--format", "json")[1])["findings"], [])

    def test_single_files(self):
        self.assertEqual(run(str(FIX / "intake" / f"2026-01-15-{U1}-coder.md"))[0], 0)
        bad = FIX / "intake" / "2026-02-30-5d2e7c41-9a0b-4f3c-b1d2-e3f4a5b6c7d8-scheduler.md"
        code, out, _ = run(str(bad))
        self.assertEqual(code, 1)
        self.assertIn("[invalid-date]", out)
        self.assertEqual(run(str(FIX / "proposals" / "2026-01-15-acme-website-status.md"))[0], 0)
        self.assertEqual(run(str(FIX / "proposals" / "2026-01-17-two-json-blocks.md"))[0], 1)

    def test_usage_errors(self):
        self.assertEqual(
            run(str(ROOT / "vault-template" / "projects" / "example-acme-website.md"))[0], 2
        )
        self.assertEqual(run(str(ROOT / "does-not-exist"))[0], 2)
        self.assertEqual(run(TEMPLATE, "--format", "xml")[0], 2)
        self.assertEqual(run()[0], 2)

    def test_script_entry_point(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), TEMPLATE, "--strict"], capture_output=True, text=True
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
