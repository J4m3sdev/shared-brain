"""Fix round D4: CI guards and docs that match the validator."""

import ast
import re
import unittest
from pathlib import Path

import _util  # noqa: F401
from brain_validate import PRIVACY_PATTERNS

ROOT = Path(__file__).resolve().parent.parent
SOURCE = (ROOT / "tools" / "brain_validate.py").read_text(encoding="utf-8")
CI = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
SPECS = "\n".join((ROOT / "docs" / name).read_text(encoding="utf-8")
                  for name in ("intake-spec.md", "proposal-spec.md"))
RULE_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
TEST_COMMAND = "python3 -m unittest discover -s tests"
BARE_SENTENCE = "Bare `python3 -m unittest` discovers no tests in this layout."


def emitted_rules():
    """Rule ids passed to Finding(...) as a constant, plus ("rule", message) tuples."""
    rules = set()
    for node in ast.walk(ast.parse(SOURCE)):
        name = getattr(getattr(node, "func", None), "id", None)
        if (isinstance(node, ast.Call) and name == "Finding"
                and len(node.args) >= 3 and isinstance(node.args[2], ast.Constant)):
            rules.add(node.args[2].value)
        if (isinstance(node, ast.Call) and name == "_schema_findings"
                and len(node.args) >= 4 and isinstance(node.args[3], ast.Constant)):
            rules.add(node.args[3].value)
        if (isinstance(node, ast.Tuple) and len(node.elts) == 2
                and isinstance(node.elts[0], ast.Constant)
                and isinstance(node.elts[0].value, str)
                and node.elts[0].value.startswith("op-")):
            rules.add(node.elts[0].value)
    return rules


def documented_rules():
    """First-column rule ids of the docs' rule tables ("## Rule ids", "## Vault-level rules")."""
    rules = set()
    tables = "\n".join(section.split("\n## ", 1)[0]
                       for section in re.split(r"^## (?:Rule ids|Vault-level rules)\n", SPECS,
                                               flags=re.M)[1:])
    for line in tables.splitlines():
        m = re.match(r"^\| `([a-z0-9<>-]+)` \|", line)
        if m and (RULE_RE.match(m.group(1)) or m.group(1) == "privacy-<name>"):
            rules.add(m.group(1))
    return rules


def doc_files():
    files = [ROOT / "README.md", ROOT / "CONTRIBUTING.md", ROOT / "AGENTS.md"]
    files += sorted((ROOT / "docs").glob("*.md")) + sorted((ROOT / "vault-template").rglob("*.md"))
    return files


class CiTests(unittest.TestCase):
    def test_checkout_pin_and_credentials(self):
        lines = CI.splitlines()
        pin = "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4"
        i = lines.index(pin)
        self.assertEqual(lines[i + 1:i + 3], ["        with:",
                                              "          persist-credentials: false"])

    def test_one_job(self):
        jobs = CI.split("\njobs:\n", 1)[1]
        self.assertEqual(len(re.findall(r"^  [A-Za-z0-9_-]+:\s*$", jobs, re.M)), 1)

    def test_test_steps_cannot_pass_with_zero_tests(self):
        steps = re.findall(r"- name: Unit tests[^\n]*\n((?:        [^\n]*\n)+)", CI)
        self.assertEqual(len(steps), 2)
        for step in steps:
            with self.subTest(step=step):
                self.assertIn("shell: bash", step)
                self.assertIn(TEST_COMMAND + ' 2>&1 | tee "$log"', step)
                self.assertIn("grep -Eq '^Ran [1-9][0-9]* test' \"$log\"", step)
        self.assertEqual(CI.count(TEST_COMMAND), 2)
        guard = re.compile(r"^Ran [1-9][0-9]* test", re.M)
        self.assertTrue(guard.search("....\nRan 12 tests in 0.1s\n\nOK"))
        self.assertTrue(guard.search("Ran 1 test in 0.1s"))
        self.assertFalse(guard.search("Ran 0 tests in 0.000s\n\nOK"))

    def test_python_versions(self):
        self.assertEqual(re.findall(r'python-version: "([0-9.]+)"', CI), ["3.12", "3.10"])


class DocsTests(unittest.TestCase):
    def test_every_emitted_rule_is_documented(self):
        documented = documented_rules()
        for rule in sorted(emitted_rules()):
            with self.subTest(rule=rule):
                self.assertIn(rule, documented)
        for pattern in PRIVACY_PATTERNS:
            with self.subTest(privacy=pattern.name):
                self.assertIn("`" + pattern.name + "`", SPECS)

    def test_every_documented_rule_exists(self):
        emitted = emitted_rules() | {"privacy-<name>"}
        for rule in sorted(documented_rules()):
            with self.subTest(rule=rule):
                self.assertIn(rule, emitted)

    def test_test_command_everywhere(self):
        for path in doc_files():
            text = path.read_text(encoding="utf-8")
            for line in text.splitlines():
                for m in re.finditer(r"python3 -m unittest\b", line):
                    with self.subTest(path=path.name, line=line[:60]):
                        rest = line[m.end():]
                        self.assertTrue(rest.startswith(" discover -s tests")
                                        or BARE_SENTENCE in line)
        for name in ("README.md", "CONTRIBUTING.md", "AGENTS.md"):
            with self.subTest(name=name):
                text = (ROOT / name).read_text(encoding="utf-8")
                self.assertIn(TEST_COMMAND, text)
                self.assertIn(BARE_SENTENCE, text)

    def test_readme_exit_codes(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("Exit code 0 means no errors (warnings keep it 0 unless you pass "
                      "`--strict`)", readme)
        self.assertIn("2 means a usage or internal error", readme)
        self.assertNotIn("0 means clean", readme)

    def test_template_status_notes(self):
        for name in ("README.md", "START HERE.md"):
            with self.subTest(name=name):
                text = (ROOT / "vault-template" / name).read_text(encoding="utf-8")
                status = text.split("## Status\n", 1)[1]
                self.assertIn("slice 1 only the validator exists", status)
                self.assertIn("accumulate in `intake/`", status)

    def test_removed_claims_stay_removed(self):
        self.assertNotIn("Only a vault with no config file at all skips", SPECS)
        self.assertNotIn("(vault runs only)", SPECS)
        self.assertIn("When `PWD` is not set, a symlinked working folder cannot be detected",
                      SPECS)
        self.assertIn("(Windows)", SPECS)


if __name__ == "__main__":
    unittest.main()
