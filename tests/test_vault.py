import hashlib
import re
import tempfile
import unittest
from pathlib import Path

import _util  # noqa: F401
from brain_validate import is_examples_root, validate_vault

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).parent / "fixtures"
U1 = "0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f"
INTAKE_NAME = f"2026-01-15-{U1}-coder.md"
PROPOSAL_NAME = "2026-01-15-acme-website-status.md"

NOTE = (
    "---\ntitle: Alpha\ndate: 2026-01-05\ntype: project\ncategory: projects\n---\n"
    "\n# Alpha\n\n## Heading\n"
)
BASE = {
    "projects/alpha.md": NOTE,
    "_index/projects.md": "---\ntitle: Projects index\ntype: index\n---\n\n- [[projects/alpha]]\n",
    "templates/project.md": (
        "---\ntitle: \"{{title}}\"\ndate: \"{{date:YYYY-MM-DD}}\"\ntype: project\n---\n"
        "\n[[{{title}}]] [[nowhere]]\n"
    ),
    "intake/README.md": "Inbox. [[not-checked]]\n",
    "intake/RECEIPTS.md": "| event_id |\n",
    "intake/proposals/.gitkeep": "",
    "Current State.md": "| Workstream |\n| --- |\n| [[projects/alpha\\|Alpha]] |\n",
}

BASE["_meta/publisher-config.json"] = (
    ROOT / "vault-template/_meta/publisher-config.json"
).read_text(encoding="utf-8")


def sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build(root, files):
    for rel, text in files.items():
        path = Path(root, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


class VaultTestCase(unittest.TestCase):
    def check(self, extra=None, drop=()):
        files = {k: v for k, v in {**BASE, **(extra or {})}.items() if k not in drop}
        with tempfile.TemporaryDirectory() as root:
            build(root, files)
            return [(f.path, f.line, f.rule, f.severity) for f in validate_vault(root)]


class VaultTests(VaultTestCase):
    def test_base_and_template_are_clean(self):
        self.assertEqual(self.check(), [])
        self.assertEqual(validate_vault(ROOT / "vault-template"), [])

    def test_wiki_links(self):
        text = "\n".join([
            "[[projects/alpha]] [[projects/alpha.md]] [[projects/alpha|Alpha]]",  # 1 good
            # 2 good
            "[[projects/alpha#Heading]] [[projects/alpha#Heading|x]] "
            "![[projects/alpha]] [[#local]]",
            "```", "[[missing-in-fence]]", "```",  # 3-5 ignored
            "Inline `[[missing-inline]]` code is ignored.",  # 6
            "[[missing]]",  # 7 broken
            "[[Projects/alpha]] [[alpha]]",  # 8 wrong case, bare stem: broken
            "[[Current State]]",  # 9 good
        ])
        found = self.check({"links.md": text})
        self.assertEqual(found, [("links.md", 7, "broken-link", "error"),
                                 ("links.md", 8, "broken-link", "error"),
                                 ("links.md", 8, "broken-link", "error")])

    def test_canonical_frontmatter(self):
        cases = {
            NOTE.replace("title: Alpha\n", ""): [(1, "note-frontmatter")],
            NOTE.replace("category: projects", "category: research"): [(5, "note-category")],
            NOTE.replace("2026-01-05", "2026-02-30"): [(3, "note-date")],
            "# No frontmatter\n": [(1, "note-frontmatter")],
            NOTE.replace("type: project", "type: project\ntype: x"): [(5, "frontmatter")],
        }
        for text, expected in cases.items():
            with self.subTest(expected=expected):
                found = self.check({"projects/alpha.md": text})
                self.assertEqual([(line, rule) for _, line, rule, _ in found], expected)

    def test_index_type(self):
        found = self.check({"_index/projects.md": "---\ntitle: x\ntype: note\n---\n"})
        self.assertEqual(found, [("_index/projects.md", 1, "index-type", "error")])

    def test_templates_are_lenient_but_need_type(self):
        found = self.check({"templates/bad.md": "---\ntitle: \"{{title}}\"\n---\n[[nowhere]]\n"})
        self.assertEqual(found, [("templates/bad.md", 1, "template-frontmatter", "error")])

    def test_intake_and_proposals(self):
        intake = (FIX / "intake" / INTAKE_NAME).read_text(encoding="utf-8")
        intake += "\n[[not-a-note]]\n"
        proposal = (FIX / "proposals" / PROPOSAL_NAME).read_text(encoding="utf-8")
        target = "projects/example-acme-website.md"
        # Point the proposal's hashes at the files this vault really has.
        proposal = re.sub(r"source_sha256: [0-9a-f]{64}",
                          "source_sha256: " + sha256(intake), proposal)
        proposal = re.sub(r'"expected_sha256": "[0-9a-f]{64}"',
                          '"expected_sha256": "' + sha256(NOTE) + '"', proposal)
        self.assertEqual(self.check({f"intake/{INTAKE_NAME}": intake, target: NOTE,
                                     f"intake/proposals/{PROPOSAL_NAME}": proposal}), [])
        found = self.check({f"intake/proposals/{PROPOSAL_NAME}": proposal, target: NOTE})
        self.assertEqual([(r, s) for _, _, r, s in found], [("source-event-missing", "warning")])
        # A misplaced Markdown file is reported and also checked as an intake note.
        found = {(r, s) for _, _, r, s in self.check({"intake/stray/x.md": "x"})}
        self.assertIn(("intake-layout", "warning"), found)
        self.assertIn(("intake-filename", "error"), found)

    def test_config_deny_list_and_bad_config(self):
        intake = (FIX / "intake" / INTAKE_NAME).read_text(encoding="utf-8")
        proposal = (FIX / "proposals" / PROPOSAL_NAME).read_text(encoding="utf-8")
        proposal = proposal.replace(
            '"path": "projects/example-acme-website.md"', '"path": "_meta/x.md"'
        )
        config_path = ROOT / "vault-template" / "_meta" / "publisher-config.json"
        config = config_path.read_text(encoding="utf-8")
        found = self.check({
            f"intake/{INTAKE_NAME}": intake,
            f"intake/proposals/{PROPOSAL_NAME}": proposal,
            "_meta/publisher-config.json": config
        })
        self.assertEqual({r for _, _, r, _ in found}, {"op-denied", "op-not-writable"})
        found = self.check({"_meta/publisher-config.json": "{\n  \"deny\": [,]\n}\n"})
        self.assertEqual(found, [("_meta/publisher-config.json", 2, "config-json", "error")])


class ExamplesRootTests(unittest.TestCase):
    def test_examples_root(self):
        intake = (FIX / "intake" / INTAKE_NAME).read_text(encoding="utf-8")
        proposal = (FIX / "proposals" / PROPOSAL_NAME).read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as root:
            build(root, {
                f"intake/{INTAKE_NAME}": intake,
                f"intake/proposals/{PROPOSAL_NAME}": proposal,
                "README.md": "[[not-checked-in-examples]]\n",
                ".brain-examples": "",
            })
            self.assertTrue(is_examples_root(root))
            self.assertEqual(validate_vault(root), [])
            build(root, {"intake/2026-01-15-bad.md": "x\n"})
            self.assertEqual({f.rule for f in validate_vault(root)}, {
                "intake-filename", "frontmatter"
            })
        self.assertFalse(is_examples_root(ROOT / "vault-template"))


if __name__ == "__main__":
    unittest.main()
