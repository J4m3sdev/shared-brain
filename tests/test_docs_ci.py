"""Fix round D4: CI guards and docs that match the validator."""

import ast
import contextlib
import io
import os
import re
import shlex
import unittest
from pathlib import Path

import _util  # noqa: F401
import brain_new_intake
import brain_publish
from brain_validate import PRIVACY_PATTERNS

ROOT = Path(__file__).resolve().parent.parent
SOURCE = (ROOT / "tools" / "brain_validate.py").read_text(encoding="utf-8")
GENERATOR = (ROOT / "tools" / "brain_new_intake.py").read_text(encoding="utf-8")
INTAKE_SPEC = (ROOT / "docs" / "intake-spec.md").read_text(encoding="utf-8")
CI = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
SPECS = "\n".join((ROOT / "docs" / name).read_text(encoding="utf-8")
                  for name in ("intake-spec.md", "proposal-spec.md"))
RULE_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
TEST_COMMAND = "python3 -m unittest discover -s tests"
BARE_SENTENCE = "Bare `python3 -m unittest` discovers no tests in this layout."
USES_PINS = [
    "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1",
    "      - uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7.1.0",
    "      - uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7.1.0",
]
LINT_STEP = "      - run: python3 tools/brain_lint_privacy.py"
PUBLISH_STEP = "      - run: python3 tools/brain_publish.py --vault vault-template --dry-run"


def emitted_rules(source=SOURCE):
    """Rule ids passed to Finding(...) or bv.Finding(...) as a constant, plus
    ("rule", message) tuples."""
    rules = set()
    for node in ast.walk(ast.parse(source)):
        func = getattr(node, "func", None)
        name = getattr(func, "id", None) or getattr(func, "attr", None)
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


def generator_documented_rules():
    """First-column rule ids of the '### Generator rule ids' table in intake-spec.md."""
    section = INTAKE_SPEC.split("### Generator rule ids\n", 1)[1].split("\n## ", 1)[0]
    return set(re.findall(r"^\| `([a-z0-9-]+)` \|", section, re.M))


def doc_files():
    files = [ROOT / "README.md", ROOT / "CONTRIBUTING.md", ROOT / "AGENTS.md"]
    files += sorted((ROOT / "docs").glob("*.md")) + sorted((ROOT / "vault-template").rglob("*.md"))
    files += sorted((ROOT / "skill").rglob("*.md")) + sorted((ROOT / "curator").rglob("*.md"))
    return files


class CiTests(unittest.TestCase):
    def test_checkout_pin_and_credentials(self):
        lines = CI.splitlines()
        pin = "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1"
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

    def test_action_pins_permissions_and_triggers_unchanged(self):
        self.assertEqual([line for line in CI.splitlines() if "uses:" in line], USES_PINS)
        head = CI.split("\njobs:\n", 1)[0]
        self.assertIn("on:\n  pull_request:\n  push:\n    branches: [main]\n", head)
        self.assertIn("permissions:\n  contents: read\n", head)
        self.assertEqual(re.findall(r"timeout-minutes: ([0-9]+)", CI), ["5"])

    def test_privacy_lint_step_follows_ruff(self):
        lines = CI.splitlines()
        self.assertEqual(lines[lines.index("      - run: ruff check .") + 1], LINT_STEP)
        self.assertEqual(CI.count("brain_lint_privacy.py"), 1)

    def test_publish_dry_run_step_follows_intake_dry_run(self):
        lines = CI.splitlines()
        i = next(k for k, line in enumerate(lines) if "brain_new_intake.py" in line)
        self.assertEqual(lines[i + 1], PUBLISH_STEP)
        self.assertEqual(CI.count("brain_publish.py"), 1)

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

    def test_every_generator_rule_is_documented(self):
        generator = emitted_rules(GENERATOR)
        self.assertIn("intake-missing", generator)
        own = generator_documented_rules()
        for rule in sorted(generator):
            with self.subTest(rule=rule):
                self.assertIn(rule, documented_rules() | own)
        for rule in sorted(own):
            with self.subTest(documented=rule):
                self.assertIn(rule, generator)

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
        # Reversed in slice 3: the publisher exists, so nothing says it does not yet.
        for name in ("README.md", "START HERE.md"):
            with self.subTest(name=name):
                text = (ROOT / "vault-template" / name).read_text(encoding="utf-8")
                status = text.split("## Status\n", 1)[1]
                self.assertNotIn("only the validator exists", status)
                self.assertNotIn("does not yet", status)
                for piece in ("`tools/brain_new_intake.py`", "`skill/brain/SKILL.md`",
                              "`curator/CURATOR.md`", "`tools/brain_publish.py`", "--approve",
                              "accumulate in `intake/`"):
                    self.assertIn(piece, status)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        # The build-slice "Status" section became "What's included" before going public.
        self.assertNotIn("## Status\n", readme)
        status = readme.split("## What's included\n", 1)[1].split("\n## ", 1)[0]
        for piece in ("`tools/brain_validate.py`", "`tools/brain_new_intake.py`",
                      "`tools/brain_publish.py`", "`tools/brain_lint_privacy.py`",
                      "`skill/brain/SKILL.md`", "`curator/CURATOR.md`", "Intentionally not built",
                      "no MCP server"):
            self.assertIn(piece, status)
        for stale in ("publisher (planned", "lint is planned", "privacy lint CLI (slice 3)",
                      "No publisher exists yet", "not built yet: slice 3"):
            for path in doc_files() + [ROOT / "SECURITY.md"]:
                with self.subTest(stale=stale, path=path.name):
                    self.assertNotIn(stale, path.read_text(encoding="utf-8"))
        for name in ("## Submit a note", "## Publish proposals", "## Privacy lint"):
            self.assertIn(name, readme)

    def test_hash_values_are_quoted(self):
        rule = "an all-digit hash would otherwise parse as an integer"
        self.assertIn(rule, (ROOT / "curator" / "CURATOR.md").read_text(encoding="utf-8"))
        self.assertIn("would otherwise parse as an integer", SPECS)
        proposals = [ROOT / "curator" / "proposal-template.md"]
        proposals += sorted((ROOT / "examples").rglob("proposals/*.md"))
        for path in proposals:
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertTrue(re.search(r"source_sha256: ", text))
                self.assertFalse(re.search(r"source_sha256: [0-9a-f]", text))

    def test_ci_generator_dry_run(self):
        line = next(line for line in CI.splitlines() if "brain_new_intake.py" in line)
        argv = shlex.split(line.split("run: ", 1)[1])
        self.assertEqual(argv[:2], ["python3", "tools/brain_new_intake.py"])
        self.assertIn("--dry-run", argv)
        args = argv[2:]
        args[args.index("--vault") + 1] = str(ROOT / args[args.index("--vault") + 1])
        before = sorted(os.listdir(ROOT / "vault-template" / "intake"))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(brain_new_intake.main(args), 0)
        self.assertEqual(sorted(os.listdir(ROOT / "vault-template" / "intake")), before)

    def test_ci_publish_dry_run(self):
        argv = shlex.split(PUBLISH_STEP.split("run: ", 1)[1])
        self.assertEqual(argv[:2], ["python3", "tools/brain_publish.py"])
        args = argv[2:]
        args[args.index("--vault") + 1] = str(ROOT / args[args.index("--vault") + 1])
        vault = ROOT / "vault-template"
        before = {p: p.read_bytes() for p in vault.rglob("*") if p.is_file()}
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(brain_publish.main(args), 0)
        self.assertEqual({p: p.read_bytes() for p in vault.rglob("*") if p.is_file()}, before)

    def test_removed_claims_stay_removed(self):
        self.assertNotIn("Only a vault with no config file at all skips", SPECS)
        self.assertNotIn("(vault runs only)", SPECS)
        self.assertIn("When `PWD` is not set, a symlinked working folder cannot be detected",
                      SPECS)
        self.assertIn("(Windows)", SPECS)


if __name__ == "__main__":
    unittest.main()
