import json
import tempfile
import unittest
from pathlib import Path

import _util  # noqa: F401
from brain_validate import load_schema, sort_findings, validate_proposal_file

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).parent / "fixtures" / "proposals"
NAME = "2026-01-15-acme-website-status.md"
HOLD_NAME = "2026-01-16-acme-launch-hold.md"
VALID = (FIX / NAME).read_text(encoding="utf-8")
HOLD = (FIX / HOLD_NAME).read_text(encoding="utf-8")
SCHEMA = load_schema("proposal")
CONFIG = json.loads(
    (ROOT / "vault-template" / "_meta" / "publisher-config.json").read_text(encoding="utf-8")
)
SHA = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
# sha256 of the fixture intake note the fixture proposals cite
SOURCE_SHA = "a0e786eff19b2bff4324c64fb3b908b32cd688183183f777bbe2db8f93d3c634"
OP_PATH = '"path": "projects/example-acme-website.md"'


def run(text, name=NAME, config=CONFIG, vault_root=None):
    return sort_findings(validate_proposal_file(name, text, SCHEMA, config, vault_root))


def rules(text, name=NAME, **kw):
    return {f.rule for f in run(text, name, **kw)}


class ProposalTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(run(VALID), [])
        self.assertEqual(run(HOLD, HOLD_NAME), [])
        self.assertEqual(run("\ufeff" + VALID.replace("\n", "\r\n")), [])

    def test_filename(self):
        self.assertEqual(rules(VALID, "proposal.md"), {"proposal-filename"})
        self.assertEqual(rules(VALID, "2026-01-15-other-id.md"), {"filename-mismatch"})
        self.assertEqual(rules(VALID, "2026-02-30-acme-website-status.md"), {"invalid-date"})

    def test_frontmatter_and_schema(self):
        self.assertEqual(
            rules(VALID.replace("2026-01-15T10:00:00", "2026-02-30T10:00:00")), {"invalid-datetime"}
        )
        self.assertEqual(rules(VALID.replace("+00:00\"", "\"")), {
            "proposal-schema", "invalid-datetime"
        })
        self.assertEqual(
            rules(VALID.replace(f"source_sha256: {SOURCE_SHA}", "source_sha256: abc123")),
            {"proposal-schema"},
        )
        self.assertEqual(
            rules(VALID.replace("mode: auto_apply", "mode: yolo")), {"proposal-schema"}
        )
        self.assertEqual(
            rules(VALID.replace("schema_version: 1", "schema_version: 1\nschema_version: 1")),
            {"frontmatter"},
        )
        findings = run(VALID.replace("status: pending", "status: done"))
        self.assertEqual([(f.line, f.rule) for f in findings], [(7, "proposal-schema")])

    def test_source_events(self):
        other = "11111111-2222-4333-8444-555555555555"
        self.assertEqual(rules(VALID.replace("  - event_id: 0f8c1e2a", "  - event_id: 11111111", 1)
                               .replace("11111111-3b4d-4c5e-8f60-7a8b9c0d1e2f", other)),
                         {"source-event-mismatch"})
        with tempfile.TemporaryDirectory() as vault:
            target = Path(vault, "projects", "example-acme-website.md")
            target.parent.mkdir()
            target.write_text("test", encoding="utf-8")  # hashes to the fixture's SHA
            findings = run(VALID, vault_root=vault)
            self.assertEqual([(f.rule, f.severity) for f in findings], [(
                "source-event-missing", "warning"
            )])
            name = "2026-01-15-0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f-coder.md"
            intake = Path(vault, "intake", name)
            intake.parent.mkdir()
            intake.write_text("x", encoding="utf-8")  # no frontmatter: no event_id either
            self.assertEqual(rules(VALID, vault_root=vault),
                             {"source-hash-mismatch", "source-event-mismatch"})
            intake.write_bytes((FIX.parent / "intake" / name).read_bytes())
            self.assertEqual(run(VALID, vault_root=vault), [])

    def test_op_paths(self):
        cases = {
            "../outside.md": {"op-path", "operations-schema"},
            "projects/../../outside.md": {"op-path", "operations-schema"},
            "/tmp/outside.md": {"op-path", "operations-schema"},
            "projects//a.md": {"op-path"},
            "intake/RECEIPTS.md": {"op-denied", "op-not-writable"},
            "Intake/x.md": {"op-denied", "op-not-writable"},
            "_meta/publisher-config.json": {"op-denied", "op-not-writable"},
            "AGENTS.md": {"op-denied", "op-not-writable"},
            "templates/project.md": {"op-not-writable"},
            "Current State.md": set(),
            "decisions/new.md": set(),
        }
        for target, expected in cases.items():
            with self.subTest(target=target):
                text = VALID.replace(OP_PATH, json.dumps({"path": target})[1:-1])
                self.assertEqual(rules(text), expected)
        # Reserved targets are refused even without a config.
        self.assertEqual(rules(VALID.replace(OP_PATH, '"path": "intake/x.md"'), config=None),
                         {"op-denied"})

    def test_operations_block(self):
        name = "2026-01-17-two-json-blocks.md"
        findings = run((FIX / name).read_text(encoding="utf-8"), name)
        self.assertEqual([(f.line, f.rule) for f in findings], [(20, "operations-block")])
        self.assertEqual(rules(VALID.replace("```json", "```")), {"operations-block"})
        unclosed = VALID.rstrip().rsplit("```", 1)[0]
        self.assertEqual(rules(unclosed), {"operations-block"})

    def test_operations_json_and_schema(self):
        findings = run(VALID.replace('"text": "- 2026', '"text" "- 2026'))
        self.assertEqual([(f.line, f.rule) for f in findings], [(29, "operations-json")])
        self.assertEqual(
            rules(VALID.replace('"append_under_heading"', '"delete_file"')), {"operations-schema"}
        )
        self.assertEqual(
            rules(VALID.replace(f'"expected_sha256": "{SHA}"', '"expected_sha256": null')),
            {"operations-schema"},
        )

    def test_sections(self):
        self.assertEqual(
            rules(VALID.replace("## Claims & Provenance", "## Claims")), {"missing-section"}
        )
        self.assertEqual(rules(VALID.replace("## Operations", "## Ops")), {"missing-section"})
        self.assertEqual(rules(VALID.replace("| quote |", "| excerpt |")), {"claims-table"})
        # VALID is auto_apply, so a row without verified_direct is also ineligible.
        self.assertEqual(rules(VALID.replace("| verified_direct |", "| maybe |")),
                         {"claims-table", "auto-apply-ineligible"})
        self.assertEqual(rules(VALID.replace("| apply |", "|")),
                         {"claims-table", "auto-apply-ineligible"})
        self.assertEqual(
            rules(VALID.replace("## Operations", "## Claims & Provenance\n\n## Operations")),
            {"duplicate-section"},
        )

    def test_review_holds(self):
        no_holds = HOLD.replace(
            "## Review Holds\n\n- Rewrites the \"Resume here\" line, so a human must approve.\n", ""
        )
        self.assertEqual(rules(no_holds, HOLD_NAME), {"missing-section"})
        empty = HOLD.replace("- Rewrites the \"Resume here\" line, so a human must approve.", "")
        self.assertEqual(rules(empty, HOLD_NAME), {"review-holds"})


if __name__ == "__main__":
    unittest.main()
