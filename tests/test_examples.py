import hashlib
import json
import unittest
from pathlib import Path

import _util  # noqa: F401
from brain_validate import is_examples_root, parse_frontmatter, validate_vault

REPO = Path(__file__).resolve().parent.parent
SAMPLE = REPO / "examples" / "vault-sample"
TARGET = "projects/example-acme-website.md"
PROPOSALS = sorted((SAMPLE / "intake" / "proposals").glob("*.md"))
INTAKES = sorted((SAMPLE / "intake").glob("*.md"))


class ExampleVaultTests(unittest.TestCase):
    def test_sample_is_clean_under_strict(self):
        self.assertTrue(is_examples_root(SAMPLE))
        self.assertEqual(len(INTAKES), 3)
        findings = validate_vault(SAMPLE)
        self.assertEqual([f.format() for f in findings], [])  # strict: no warnings either

    def test_source_hashes_match_intake_bytes(self):
        self.assertEqual(len(PROPOSALS), 2)
        cited = set()
        for proposal in PROPOSALS:
            data, _, _ = parse_frontmatter(proposal.read_text(encoding="utf-8"))
            for event in data["source_events"]:
                with self.subTest(proposal=proposal.name, intake=event["intake_path"]):
                    data_bytes = (SAMPLE / event["intake_path"]).read_bytes()
                    actual = hashlib.sha256(data_bytes).hexdigest()
                    self.assertEqual(event["source_sha256"], actual)
                    cited.add(event["intake_path"])
        self.assertEqual(cited, {f"intake/{p.name}" for p in INTAKES})

    def test_modes_and_agents(self):
        modes = sorted(
            parse_frontmatter(p.read_text(encoding="utf-8"))[0]["mode"] for p in PROPOSALS
        )
        self.assertEqual(modes, ["auto_apply", "review_hold"])
        agents = {p.stem.rsplit("-", 1)[1] for p in INTAKES}
        self.assertEqual(agents, {"coder", "chatbot", "scheduler"})


    def test_expected_hashes_match_template_note(self):
        """Every op on the template's example note must pin that note's current hash."""
        actual = hashlib.sha256((REPO / "vault-template" / TARGET).read_bytes()).hexdigest()
        checked = 0
        for proposal in PROPOSALS:
            text = proposal.read_text(encoding="utf-8")
            block = text.split("```json\n", 1)[1].split("\n```", 1)[0]
            for op in json.loads(block)["operations"]:
                if op["path"] == TARGET:
                    with self.subTest(proposal=proposal.name, op=op["op"]):
                        self.assertEqual(op["expected_sha256"], actual)
                    checked += 1
        self.assertEqual(checked, 2)


if __name__ == "__main__":
    unittest.main()
