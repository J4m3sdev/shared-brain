import unittest

import _util  # noqa: F401
from brain_validate import load_schema, validate_schema

UUID = "0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f"
SHA = "ab" * 32


class IntakeSchemaTests(unittest.TestCase):
    schema = load_schema("intake")
    good = {"source": "planning meeting notes", "agent": "coder", "date": "2026-01-05",
            "scope": "projects/example-acme-website", "event_id": UUID}

    def test_valid(self):
        self.assertEqual(validate_schema(self.good, self.schema), [])

    def test_errors(self):
        cases = [
            ({"event_id": UUID.upper()}, "$.event_id"),
            ({"agent": "Coder"}, "$.agent"),
            ({"date": "2026-1-5"}, "$.date"),
            ({"scope": ""}, "at least 1"),
            ({"source": 5}, "expected string, got integer"),
            ({"extra": "x"}, "unexpected property #6"),
        ]
        for change, fragment in cases:
            with self.subTest(change=change):
                errors = validate_schema({**self.good, **change}, self.schema)
                self.assertTrue(any(fragment in e for e in errors), errors)
        missing = dict(self.good)
        del missing["scope"]
        self.assertEqual(validate_schema(missing, self.schema), [
            "$: missing required property 'scope'"
        ])


class ProposalSchemaTests(unittest.TestCase):
    schema = load_schema("proposal")
    good = {
        "schema_version": 1, "proposal_id": "acme-website-status",
        "created_at": "2026-01-15T09:30:00+00:00",
        "created_by": "curator", "mode": "auto_apply", "status": "pending",
        "source_events": [{"event_id": UUID, "intake_path": f"intake/2026-01-15-{UUID}-coder.md",
                           "source_sha256": SHA}],
    }

    def ops(self, *operations):
        return validate_schema({"operations": list(operations)}, {"$ref": "#/$defs/operations"},
                               defs=self.schema["$defs"])

    def test_valid(self):
        self.assertEqual(validate_schema(self.good, self.schema), [])

    def test_frontmatter_errors(self):
        cases = [
            ({"schema_version": "1"}, "expected integer"),
            ({"schema_version": True}, "expected integer"),
            ({"schema_version": 2}, "must be 1"),
            ({"mode": "yolo"}, "must be one of"),
            ({"created_at": "2026-01-15T09:30:00"}, "$.created_at"),
            ({"source_events": []}, "at least 1 item"),
            ({"source_events": [
                {"event_id": UUID, "intake_path": "notes/x.md", "source_sha256": "abc"}
            ]},
             "$.source_events[0].intake_path"),
        ]
        for change, fragment in cases:
            with self.subTest(change=change):
                errors = validate_schema({**self.good, **change}, self.schema)
                self.assertTrue(any(fragment in e for e in errors), errors)

    def test_operations(self):
        create = {
            "op": "create_file",
            "path": "projects/new.md",
            "expected_sha256": None,
            "content": "# New\n"
        }
        replace = {"op": "replace_once", "path": "projects/a.md", "expected_sha256": SHA,
                   "old_text": "old", "new_text": ""}
        append = {"op": "append_under_heading", "path": "Current State.md", "expected_sha256": SHA,
                  "heading": "## Recently closed", "text": "- item"}
        self.assertEqual(self.ops(create, replace, append), [])
        self.assertTrue(self.ops())  # minItems
        bad = [
            {**create, "extra": 1},
            {**create, "expected_sha256": SHA},
            {**replace, "expected_sha256": None},
            {**append, "op": "delete_file"},
            {**create, "path": "/etc/x"},
            {**create, "path": "../outside.md"},
            {**create, "path": "projects/../../x.md"},
            {**create, "path": "C:/x.md"},
        ]
        for op in bad:
            with self.subTest(op=op):
                errors = self.ops(op)
                self.assertIn("$.operations[0]: does not match any allowed shape", errors)
        self.assertEqual(self.ops({**create, "path": "projects/a..b.md"}), [])


class ValidatorTests(unittest.TestCase):
    def test_unsupported_keyword_raises(self):
        with self.assertRaises(ValueError):
            validate_schema("x", {"maxLength": 3})
        with self.assertRaises(ValueError):
            validate_schema("x", {"$ref": "#/$defs/missing"})

    def test_one_of_ambiguous(self):
        errors = validate_schema("x", {"oneOf": [{"type": "string"}, {"minLength": 1}]})
        self.assertEqual(errors, ["$: matches more than one allowed shape"])

    def test_type_list_and_additional_schema(self):
        schema = {"type": "object", "additionalProperties": {"type": ["string", "null"]}}
        self.assertEqual(validate_schema({"a": None, "b": "x"}, schema), [])
        self.assertEqual(validate_schema({"a": 1}, schema), [
            "$.<property #1>: expected string or null, got integer"
        ])


if __name__ == "__main__":
    unittest.main()
