import unittest

import _util  # noqa: F401
from brain_validate import FrontmatterError, parse_frontmatter


def fm(body: str) -> str:
    return "---\n" + body + "---\nBody text\n"


class ParseFrontmatterTests(unittest.TestCase):
    def test_scalars(self):
        data, body, start = parse_frontmatter(fm(
            "a: plain value\nb: 'it''s'\nc: \"say \\\"hi\\\"\"\nd: 2026-01-05\ne: '2026-01-05'\n"
            "n: 7\nt: true\nz: null\ncomment: x # trailing\n"))
        self.assertEqual(data, {"a": "plain value", "b": "it's", "c": 'say "hi"', "d": "2026-01-05",
                                "e": "2026-01-05", "n": 7, "t": True, "z": None, "comment": "x"})
        self.assertEqual(body, "Body text\n")
        self.assertEqual(start, 12)

    def test_no_frontmatter(self):
        data, body, start = parse_frontmatter("# Title\n")
        self.assertIsNone(data)
        self.assertEqual((body, start), ("# Title\n", 1))

    def test_bom_and_crlf(self):
        data, body, start = parse_frontmatter("\ufeff---\r\nk: v\r\n---\r\nhello\r\n")
        self.assertEqual(data, {"k": "v"})
        self.assertEqual(body, "hello\n")
        self.assertEqual(start, 4)

    def test_lists(self):
        data, _, _ = parse_frontmatter(fm(
            "tags: [a, 'b, c', \"d\"]\nempty: []\nitems:\n  - one\n  - 'two'\n"
            "flat:\n- x\nafter: y\n"))
        self.assertEqual(data["tags"], ["a", "b, c", "d"])
        self.assertEqual(data["empty"], [])
        self.assertEqual(data["items"], ["one", "two"])
        self.assertEqual(data["flat"], ["x"])
        self.assertEqual(data["after"], "y")

    def test_list_of_mappings(self):
        data, _, _ = parse_frontmatter(fm(
            "source_events:\n  - event_id: abc\n    intake_path: intake/x.md\n\n"
            "  - event_id: def\n    intake_path: \"intake/y.md\"\nnext: 1\n"))
        self.assertEqual(data["source_events"], [
            {"event_id": "abc", "intake_path": "intake/x.md"},
            {"event_id": "def", "intake_path": "intake/y.md"},
        ])
        self.assertEqual(data["next"], 1)

    def test_bare_key_is_none(self):
        data, _, _ = parse_frontmatter(fm("k:\nother: v\n"))
        self.assertEqual(data, {"k": None, "other": "v"})

    def assertRejected(self, text, line, fragment):
        with self.assertRaises(FrontmatterError) as ctx:
            parse_frontmatter(text)
        self.assertEqual(ctx.exception.line, line)
        self.assertIn(fragment, ctx.exception.msg)

    def test_errors(self):
        self.assertRejected("---\nk: v\nno close\n", 1, "no closing")
        self.assertRejected(fm("k: a\nk: b\n"), 3, "duplicate key")
        self.assertRejected(fm("m: {a: 1}\n"), 2, "unsupported")
        self.assertRejected(fm("m: |\n  text\n"), 2, "unsupported")
        self.assertRejected(fm("m: a: b\n"), 2, "quote it")
        self.assertRejected(fm("m: [a, [b]]\n"), 2, "nested")
        self.assertRejected(fm("m: [a, b\n"), 2, "unterminated")
        self.assertRejected(fm("m: \"open\n"), 2, "unterminated")
        self.assertRejected(fm("m: \"bad \\q\"\n"), 2, "escape")
        self.assertRejected(fm("m: 'x' y\n"), 2, "unexpected text")
        self.assertRejected(fm("  k: v\n"), 2, "indentation")
        self.assertRejected(fm("\tk: v\n"), 2, "tabs")
        self.assertRejected(fm("k:\n\t- v\n"), 3, "tabs")
        self.assertRejected(fm("- orphan\n"), 2, "without a bare")
        self.assertRejected(fm("k: v\n- orphan\n"), 3, "without a bare")
        self.assertRejected(fm("k:\n  -\n"), 3, "empty list item")
        self.assertRejected(fm("k:\n  - a\n    - b\n"), 4, "unsupported nesting")
        self.assertRejected(fm("k:\n  - a: 1\n    a: 2\n"), 4, "duplicate key")
        self.assertRejected(fm("k:\n  - a:\n      b: 1\n"), 3, "nested blocks")
        self.assertRejected(fm("key without colon\n"), 2, "expected 'key: value'")
        self.assertRejected(fm("k:v\n"), 2, "expected 'key: value'")


if __name__ == "__main__":
    unittest.main()
