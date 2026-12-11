"""Fix round D3: strict JSON, reserved targets, provenance, schema fixes, HTML comments,
proposal semantics."""

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import _util  # noqa: F401
import brain_validate as bv
from brain_validate import (
    load_config,
    validate_intake_file,
    validate_proposal_file,
    validate_single_file,
    validate_vault,
)
from test_audit_c1 import (
    INTAKE,
    INTAKE_NAME,
    JSON_LINE,
    PROPOSAL,
    PROPOSAL_NAME,
    SCHEMAS,
    build,
    with_ops,
)

ROOT = Path(__file__).resolve().parent.parent
CONFIG_TEXT = (ROOT / "vault-template/_meta/publisher-config.json").read_text(encoding="utf-8")
CONFIG = json.loads(CONFIG_TEXT)
TARGET = "projects/example-acme-website.md"
PROJECT = ("---\ntitle: x\ndate: 2026-01-15\ntype: project\ncategory: projects\n---\n\n"
           "## Sources and history\n")
HEX64 = re.compile(r"[0-9a-f]{64}")
MARKER = "zqxmarker"


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def live(proposal, target_text=PROJECT):
    """The proposal with expected_sha256 values pointing at target_text."""
    return re.sub(r'"expected_sha256": "[0-9a-f]{64}"',
                  '"expected_sha256": "' + sha(target_text) + '"', proposal)


def review_hold(text):
    return text.replace("mode: auto_apply", "mode: review_hold").replace(
        "## Operations", "## Review Holds\n\nNeeds a human.\n\n## Operations")


def ops(*items):
    return with_ops('{"operations": [\n  ' + ",\n  ".join(items) + "\n]}")


def op(kind, path, extra=""):
    fields = {"create_file": '"expected_sha256": null, "content": "x"',
              "append_under_heading": '"expected_sha256": "' + sha(PROJECT)
              + '", "heading": "## Sources and history", "text": "x"',
              "replace_once": '"expected_sha256": "' + sha(PROJECT)
              + '", "old_text": "x", "new_text": "y"'}[kind]
    return '{"op": "' + kind + '", "path": "' + path + '", ' + fields + extra + "}"


def full_vault(proposal=None, config=CONFIG_TEXT, extra=None):
    files = {"intake/" + INTAKE_NAME: INTAKE, TARGET: PROJECT,
             "intake/proposals/" + PROPOSAL_NAME: proposal or live(PROPOSAL)}
    if config is not None:
        files["_meta/publisher-config.json"] = config
    files.update(extra or {})
    return files


def vault_findings(files):
    with tempfile.TemporaryDirectory() as root:
        build(root, files)
        return validate_vault(root)


def proposal_findings(files):
    return [f for f in vault_findings(files) if f.path.startswith("intake/proposals/")]


def rules_of(found):
    return {f.rule for f in found}


# ---------------------------------------------------------------- item 1

class StrictJsonTests(unittest.TestCase):
    def test_operations(self):
        good = op("create_file", "projects/new.md")
        cases = {
            "in an operation": good[:-1] + ', "' + MARKER + '": 1, "' + MARKER + '": 2}',
            "top level": None,
            "nested": good[:-1] + ', "x": {"' + MARKER + '": 1, "' + MARKER + '": 2}}',
            "NaN": good.replace("null", "NaN"),
            "Infinity": good.replace("null", "-Infinity"),
        }
        for label, item in cases.items():
            with self.subTest(label=label):
                if item is None:
                    text = with_ops('{"operations": [' + good + '], "operations": []}')
                else:
                    text = ops(item)
                found = validate_proposal_file(PROPOSAL_NAME, text, SCHEMAS["proposal"], CONFIG)
                json_errors = [f for f in found if f.rule == "operations-json"]
                self.assertEqual([f.line for f in json_errors], [JSON_LINE])
                self.assertNotIn(MARKER, json_errors[0].message)
                self.assertNotIn("operations-schema", rules_of(found))

    def test_config(self):
        bad = {"NaN version": CONFIG_TEXT.replace('"version": 1', '"version": NaN'),
               "duplicate": CONFIG_TEXT.replace('"version": 1', '"deny": [], "version": 1'),
               "nested duplicate": CONFIG_TEXT.replace('"default": "review_hold"',
                                                       '"default": 1, "default": 2')}
        for label, text in bad.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as root:
                build(root, {"_meta/publisher-config.json": text})
                config, found = load_config(root)
                self.assertEqual(config, {"writable_roots": [], "deny": []})
                self.assertEqual(rules_of(found), {"config-json"})

    def test_strict_loader(self):
        self.assertEqual(bv._strict_json_loads('{"a": [{"b": 1}, {"b": 2}]}'),
                         {"a": [{"b": 1}, {"b": 2}]})
        for text in ('{"a": 1, "a": 1}', '[{"b": {"c": 1, "c": 1}}]', "NaN", "[Infinity]"):
            with self.subTest(text=text), self.assertRaises(bv.StrictJSONError):
                bv._strict_json_loads(text)


# ---------------------------------------------------------------- item 2

class ReservedTargetTests(unittest.TestCase):
    RESERVED = ["intake/x.md", "intake/proposals/x.md", "intake/RECEIPTS.md", "_meta/x.md",
                "AGENTS.md", "CLAUDE.md", "START HERE.md", "README.md", "Dashboard.md",
                "Intake/X.md", "_META/x.md", "agents.md", "start here.md", "DASHBOARD.MD",
                "intake\\\\x.md"]

    def rules(self, target, config):
        text = review_hold(ops(op("create_file", target)))
        return rules_of(validate_proposal_file(PROPOSAL_NAME, text, SCHEMAS["proposal"],
                                               config))

    def test_reserved_names_with_and_without_config(self):
        permissive = {"writable_roots": ["intake/", "_meta/", "AGENTS.md", "Dashboard.md",
                                         "README.md"], "deny": []}
        for target in self.RESERVED:
            for label, config in (("none", None), ("template", CONFIG),
                                  ("permissive", permissive)):
                with self.subTest(target=target, config=label):
                    self.assertIn("op-denied", self.rules(target, config))
        dot = self.rules(".obsidian/x.md", None)
        self.assertTrue({"op-denied", "op-path"} <= dot)

    def test_ordinary_targets(self):
        self.assertEqual(self.rules("projects/new.md", CONFIG), set())
        self.assertEqual(self.rules("Current State.md", CONFIG), set())
        self.assertEqual(self.rules("projects/new.md", None), set())
        extra = {**CONFIG, "deny": ["projects/"]}
        self.assertIn("op-denied", self.rules("projects/new.md", extra))

    def test_missing_config_in_full_vault(self):
        found = vault_findings(full_vault(config=None))
        self.assertIn(("_meta/publisher-config.json", "config-missing", "error"),
                      {(f.path, f.rule, f.severity) for f in found})
        self.assertIn("op-not-writable", rules_of(found))

    def test_missing_config_in_examples_and_loose_files(self):
        files = {"intake/" + INTAKE_NAME: INTAKE, ".brain-examples": "",
                 "intake/proposals/" + PROPOSAL_NAME: ops(op("create_file", "intake/x.md"))}
        found = vault_findings(files)
        self.assertNotIn("config-missing", rules_of(found))
        self.assertIn("op-denied", rules_of(found))
        with tempfile.TemporaryDirectory() as root:
            build(root, {"proposals/" + PROPOSAL_NAME: ops(op("create_file", "AGENTS.md")),
                         "proposals/x/" + PROPOSAL_NAME: PROPOSAL})
            loose = validate_single_file(os.path.join(root, "proposals", PROPOSAL_NAME))
            self.assertEqual(rules_of(loose), {"op-denied"})

    def test_missing_config_single_file_in_full_vault(self):
        with tempfile.TemporaryDirectory() as root:
            build(root, full_vault(config=None))
            found = validate_single_file(os.path.join(root, "intake", "proposals",
                                                      PROPOSAL_NAME))
            paths = {f.path for f in found if f.rule == "config-missing"}
            self.assertEqual(paths, {Path(root, "_meta/publisher-config.json").as_posix()})


# ---------------------------------------------------------------- item 3

class ProvenanceTests(unittest.TestCase):
    def test_full_vault_passes(self):
        self.assertEqual(vault_findings(full_vault()), [])

    def test_hash_mismatch(self):
        files = full_vault(extra={"intake/" + INTAKE_NAME: INTAKE + "\nedited\n"})
        found = [f for f in proposal_findings(files) if f.rule == "source-hash-mismatch"]
        self.assertEqual([(f.line, f.message) for f in found],
                         [(8, "source_events[0].source_sha256 does not match the intake file")])
        self.assertFalse(HEX64.search(found[0].message))

    def test_event_id_must_match_cited_note(self):
        other = "11111111-2222-4333-8444-555555555555"
        edited = INTAKE.replace("event_id: 0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f",
                                "event_id: " + other)
        proposal = re.sub(r"source_sha256: [0-9a-f]{64}", "source_sha256: " + sha(edited),
                          live(PROPOSAL))
        found = proposal_findings(full_vault(proposal, extra={"intake/" + INTAKE_NAME: edited}))
        self.assertEqual(rules_of(found), {"source-event-mismatch"})

    def test_duplicate_event_ids(self):
        twin = INTAKE_NAME.replace("-coder.md", "-chatbot.md")
        found = vault_findings(full_vault(extra={
            "intake/" + twin: INTAKE.replace("agent: coder", "agent: chatbot")}))
        dups = sorted((f.path, f.message) for f in found if f.rule == "duplicate-event-id")
        self.assertEqual(dups, [("intake/" + twin, "event_id is also used by intake/"
                                 + INTAKE_NAME),
                                ("intake/" + INTAKE_NAME, "event_id is also used by intake/"
                                 + twin)])

    def test_single_file_mode_has_no_duplicate_index(self):
        twin = INTAKE_NAME.replace("-coder.md", "-chatbot.md")
        with tempfile.TemporaryDirectory() as root:
            build(root, full_vault(extra={
                "intake/" + twin: INTAKE.replace("agent: coder", "agent: chatbot")}))
            for name in (INTAKE_NAME, twin):
                with self.subTest(name=name):
                    self.assertEqual(validate_single_file(os.path.join(root, "intake", name)),
                                     [])
            proposal = os.path.join(root, "intake", "proposals", PROPOSAL_NAME)
            self.assertEqual(validate_single_file(proposal), [])


# ---------------------------------------------------------------- item 4

class SchemaFixTests(unittest.TestCase):
    def intake_rules(self, source):
        text = INTAKE.replace(
            'source: "Launch checklist in the acme/website repository, reviewed 2026-01-15"',
            "source: " + source)
        return rules_of(validate_intake_file(INTAKE_NAME, text, SCHEMAS["intake"]))

    def test_blank_source_and_scope(self):
        for value in ('"   "', '"\\t"', '" \\t "'):
            with self.subTest(value=value):
                self.assertIn("intake-schema", self.intake_rules(value))
                text = INTAKE.replace("scope: projects/example-acme-website", "scope: " + value)
                self.assertIn("intake-schema", rules_of(validate_intake_file(
                    INTAKE_NAME, text, SCHEMAS["intake"])))
        self.assertEqual(self.intake_rules("Launch checklist"), set())
        self.assertEqual(self.intake_rules('" padded value "'), set())

    def test_created_at_offset(self):
        for offset, ok in (("+05:30", True), ("-23:59", True), ("Z", True),
                           ("+00:60", False), ("+24:00", False), ("-99:00", False)):
            text = PROPOSAL.replace('"2026-01-15T10:00:00+00:00"',
                                    '"2026-01-15T10:00:00' + offset + '"')
            with self.subTest(offset=offset):
                found = rules_of(validate_proposal_file(PROPOSAL_NAME, text,
                                                        SCHEMAS["proposal"], CONFIG))
                self.assertEqual("invalid-datetime" not in found, ok)


# ---------------------------------------------------------------- item 5

class ExamplesAgainstTemplateTests(unittest.TestCase):
    def test_examples_apply_to_the_template(self):
        """The example proposals cite the template's project note by its real hash."""
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "vault")
            shutil.copytree(ROOT / "vault-template", root)
            shutil.copytree(ROOT / "examples/vault-sample/intake", os.path.join(root, "intake"),
                            dirs_exist_ok=True)
            self.assertEqual(validate_vault(root), [])
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(bv.main([root, "--strict"]), 0)


# ---------------------------------------------------------------- item 6

class HtmlCommentTests(unittest.TestCase):
    def test_proposal(self):
        text = live(PROPOSAL).replace("## Operations", "<!--\n## Operations")
        text = text.rstrip("\n") + "\n-->\n"
        found = [f for f in validate_proposal_file(PROPOSAL_NAME, text, SCHEMAS["proposal"],
                                                   CONFIG) if f.rule == "html-comment"]
        # Slice 3: the stray closing '-->' is reported too.
        self.assertEqual([(f.severity, f.message.count("<")) for f in found], [("error", 0)] * 2)
        fenced = live(PROPOSAL).replace('"text": "- 2026', '"text": "<!-- x --> - 2026')
        self.assertNotIn("html-comment", rules_of(validate_proposal_file(
            PROPOSAL_NAME, fenced, SCHEMAS["proposal"], CONFIG)))

    def test_intake(self):
        text = INTAKE + "\n<!-- hidden note -->\n"
        found = [f for f in validate_intake_file(INTAKE_NAME, text, SCHEMAS["intake"])
                 if f.rule == "html-comment"]
        self.assertEqual([(f.line, f.severity) for f in found],
                         [(text.count("\n"), "warning")])
        with tempfile.TemporaryDirectory() as root:
            proposal = re.sub(r"source_sha256: [0-9a-f]{64}", "source_sha256: " + sha(text),
                              live(PROPOSAL))
            build(root, full_vault(proposal, extra={"intake/" + INTAKE_NAME: text}))
            found = [f for f in validate_vault(root) if f.rule == "html-comment"]
            self.assertEqual([f.severity for f in found], ["warning"])
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(bv.main([root]), 0)
                self.assertEqual(bv.main([root, "--strict"]), 1)


# ---------------------------------------------------------------- item 7

class SemanticTests(unittest.TestCase):
    def test_auto_apply_operations(self):
        text = ops(op("replace_once", TARGET))
        found = validate_proposal_file(PROPOSAL_NAME, text, SCHEMAS["proposal"], CONFIG)
        self.assertEqual([(f.rule, f.line) for f in found],
                         [("auto-apply-ineligible", JSON_LINE)])
        self.assertEqual(validate_proposal_file(PROPOSAL_NAME, review_hold(text),
                                                SCHEMAS["proposal"], CONFIG), [])

    def test_auto_apply_claims(self):
        for level in ("reported_claim", "contradiction"):
            text = PROPOSAL.replace("| verified_direct |", "| " + level + " |")
            with self.subTest(level=level):
                found = validate_proposal_file(PROPOSAL_NAME, text, SCHEMAS["proposal"], CONFIG)
                self.assertEqual([f.rule for f in found], ["auto-apply-ineligible"])
                self.assertEqual(validate_proposal_file(PROPOSAL_NAME, review_hold(text),
                                                        SCHEMAS["proposal"], CONFIG), [])

    def test_targets_in_full_vault(self):
        cases = {"create-exists": ops(op("create_file", TARGET)),
                 "target-missing": ops(op("append_under_heading", "projects/missing.md")),
                 "expected-hash-mismatch": live(PROPOSAL, PROJECT + "edited\n"),
                 None: ops(op("create_file", "projects/new.md"),
                           op("append_under_heading", TARGET))}
        for rule, proposal in cases.items():
            with self.subTest(rule=rule):
                found = proposal_findings(full_vault(proposal))
                self.assertEqual(rules_of(found), {rule} if rule else set())
                for f in found:
                    self.assertFalse(HEX64.search(f.message))
        replace = review_hold(ops(op("replace_once", "projects/missing.md")))
        self.assertEqual(rules_of(proposal_findings(full_vault(replace))), {"target-missing"})

    def test_no_target_checks_without_a_real_vault(self):
        proposal = ops(op("append_under_heading", "projects/missing.md"),
                       op("create_file", TARGET))
        examples = {"intake/" + INTAKE_NAME: INTAKE, "intake/proposals/" + PROPOSAL_NAME:
                    proposal, ".brain-examples": ""}
        self.assertEqual(vault_findings(examples), [])
        self.assertEqual(validate_proposal_file(PROPOSAL_NAME, proposal, SCHEMAS["proposal"],
                                                CONFIG), [])


if __name__ == "__main__":
    unittest.main()
