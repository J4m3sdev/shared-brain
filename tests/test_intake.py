import unittest
from pathlib import Path

import _util  # noqa: F401
from brain_validate import load_schema, sort_findings, validate_intake_file

FIX = Path(__file__).parent / "fixtures" / "intake"
U1 = "0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f"
NAME = f"intake/2026-01-15-{U1}-coder.md"
VALID = (FIX / f"2026-01-15-{U1}-coder.md").read_text(encoding="utf-8")
SCHEMA = load_schema("intake")


def run(text, name=NAME):
    return sort_findings(validate_intake_file(name, text, SCHEMA))


def rules(text, name=NAME):
    return {f.rule for f in run(text, name)}


class IntakeTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(run(VALID), [])

    def test_bom_crlf_and_quoted_date(self):
        quoted = VALID.replace("date: 2026-01-15", "date: '2026-01-15'")
        text = "\ufeff" + quoted.replace("\n", "\r\n")
        self.assertEqual(run(text), [])

    def test_fixture_agent_mismatch(self):
        name = f"2026-01-15-{U1}-chatbot.md"
        findings = run((FIX / name).read_text(encoding="utf-8"), name)
        self.assertEqual([(f.line, f.rule) for f in findings], [(3, "filename-mismatch")])

    def test_fixture_feb_30_and_code_block(self):
        name = "2026-02-30-5d2e7c41-9a0b-4f3c-b1d2-e3f4a5b6c7d8-scheduler.md"
        findings = run((FIX / name).read_text(encoding="utf-8"), name)
        self.assertEqual([(f.line, f.rule) for f in findings],
                         [(1, "invalid-date"), (4, "invalid-date"), (11, "no-code-blocks")])

    def test_filename_rules(self):
        self.assertIn("intake-filename", rules(VALID, f"2026-01-15-{U1.upper()}-coder.md"))
        self.assertIn("intake-filename", rules(VALID, "notes.md"))
        other = "11111111-2222-4333-8444-555555555555"
        self.assertEqual(rules(VALID, f"2026-01-15-{other}-coder.md"), {"filename-mismatch"})
        self.assertEqual(rules(VALID, f"2026-01-16-{U1}-coder.md"), {"filename-mismatch"})

    def test_schema_failures(self):
        self.assertEqual(
            rules(VALID.replace("scope: projects/example-acme-website\n", "")), {"intake-schema"}
        )
        self.assertEqual(rules(VALID.replace("scope:", "tags: [a]\nscope:")), {"intake-schema"})
        self.assertEqual(rules(VALID.replace(f"event_id: {U1}", f"event_id: {U1.upper()}")),
                         {"intake-schema", "filename-mismatch"})

    def test_frontmatter_errors(self):
        self.assertEqual(
            rules(VALID.replace("agent: coder", "agent: coder\nagent: coder")), {"frontmatter"}
        )
        self.assertEqual(rules(VALID.replace("---\n\n# Acme", "\n# Acme")), {"frontmatter"})
        self.assertEqual(rules("# no frontmatter\n"), {"frontmatter"})

    def test_empty_body(self):
        head = VALID.split("# Acme")[0]
        for body in ("  \n", " \ufeff\n", "\u200b\u2060", "\ufeff\ufeff"):
            with self.subTest(body=body):
                self.assertEqual(rules(head + body), {"empty-body"})

    def test_privacy(self):
        address = ".".join(["10", "0", "0", "5"])
        host = "nas." + "ts" + ".net"
        text = VALID + f"\nThe server is {address}.\nIt is also {host}.\n"
        findings = [(f.line, f.rule) for f in run(text)]
        self.assertEqual(findings, [(16, "privacy-ipv4-address"), (17, "privacy-private-hostname")])


if __name__ == "__main__":
    unittest.main()
