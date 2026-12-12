"""Synthetic, isolated fixtures for the local query tool."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import _util  # noqa: F401
import brain_query as bq

ROOT = Path(__file__).resolve().parents[1]
FIRST = "projects/alpha.md"
SECOND = "projects/beta.md"


class QueryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.vault = base / "vault"
        self.cache = base / "private"
        self.cache.mkdir(mode=0o700)
        self.index = self.cache / bq.INDEX
        session = mock.patch.dict(os.environ, {"BRAIN_QUERY_HOME": str(self.cache)})
        session.start()
        self.addCleanup(session.stop)
        self.note(FIRST, "Acme", "Project One")
        self.grant(FIRST)

    def note(self, path, title, alias, *, age=1, summary="Approved draft"):
        file = self.vault / path
        file.parent.mkdir(parents=True, exist_ok=True)
        fields = {"category": "projects", "type": "project",
                  "title": title, "aliases": [alias], "summary": summary,
                  "status": "active", "verification_state": "reported"}
        if age is not None:
            fields["evidence_as_of"] = (date.today() - timedelta(days=age)).isoformat()
        meta = "".join(f"{k}: {json.dumps(v)}\n" for k, v in fields.items())
        file.write_text(f"---\n{meta}---\nBody marker\n", encoding="utf-8")
        return file

    def grant(self, *paths, store=None):
        policy = (store or self.cache) / bq.POLICY
        data = {"vault": str(self.vault), "zone": "studio", "paths": list(paths)}
        policy.write_text(json.dumps(data), encoding="utf-8")
        policy.chmod(0o600)

    def ask(self, term="Acme", **options):
        return bq.query(self.vault, "studio", term, **options)

    def build(self):
        self.assertEqual(self.ask(None, rebuild=True)["result"], "INDEXED")

    def test_alias_title_stem_and_exact_path(self):
        self.build()
        for term in (" project  ONE ", "Acme", "alpha", FIRST, FIRST[:-3]):
            with self.subTest(term=term):
                hit = self.ask(term)
                self.assertEqual(hit["result"], "FOUND")
                self.assertEqual(hit["path"], FIRST)
                self.assertEqual(hit["summary"], "Approved draft")
                self.assertNotIn("aliases", hit)
        self.assertNotIn("Body marker", self.index.read_text(encoding="utf-8"))
        self.assertEqual(self.index.stat().st_mode & 0o077, 0)

    def test_ambiguous_alias_and_exact_title_priority(self):
        self.note(SECOND, "Other", "Project One")
        self.grant(FIRST, SECOND)
        self.build()
        self.assertEqual(self.ask("project one"), {"result": "AMBIGUOUS"})
        self.assertEqual(self.ask(SECOND)["path"], SECOND)
        self.note(SECOND, "Project One", "Two")
        self.build()
        self.assertEqual(self.ask("Project One")["path"], SECOND)

    def test_evidence_age(self):
        self.build()
        self.assertEqual(self.ask(max_age=2)["result"], "FOUND")
        self.assertEqual(self.ask(max_age=0), {"result": "STALE"})
        self.note(FIRST, "Acme", "One", age=None)
        self.build()
        self.assertIsNone(self.ask()["evidence_as_of"])
        self.assertEqual(self.ask(max_age=90), {"result": "STALE"})
        self.note(FIRST, "Acme", "One", age=-10)
        self.build()
        self.assertEqual(self.ask(), {"result": "STALE"})

    def test_canonical_templates_do_not_invent_evidence(self):
        templates = ROOT / "vault-template" / "templates"
        for kind in ("daily-note", "decision", "meeting", "person", "project", "research"):
            source = templates / f"{kind}.md"
            text = source.read_text(encoding="utf-8")
            text = text.replace("{{title}}", "Acme").replace("{{date:YYYY-MM-DD}}",
                                                            date.today().isoformat())
            data, _, _ = bq.bv.parse_frontmatter(text)
            with self.subTest(template=source.name):
                self.assertEqual(data["aliases"], [])
                self.assertIsNone(data["summary"])
                self.assertIsNone(data["evidence_as_of"])
                path = data["category"] + "/acme.md"
                note = self.vault / path
                note.parent.mkdir(exist_ok=True)
                note.write_text(text, encoding="utf-8")
                self.grant(path)
                self.build()
                self.assertEqual(self.ask()["result"], "FOUND")
                self.assertEqual(self.ask(max_age=1), {"result": "STALE"})

    def test_documented_query_example(self):
        guide = ROOT / "docs" / "query.md"
        example = guide.read_text(encoding="utf-8").split("```yaml\n", 1)[1].split("```", 1)[0]
        (self.vault / FIRST).write_text(example, encoding="utf-8")
        self.build()
        result = self.ask("Studio Alpha")
        self.assertEqual(result["path"], FIRST)
        self.assertEqual(result["evidence_as_of"], "2026-01-15")
        self.assertIn("contact form", result["summary"])

    def test_missing_index_and_changed_sibling_are_stale(self):
        self.assertEqual(self.ask(), {"result": "STALE"})
        other = self.note(SECOND, "Other", "Another")
        self.grant(FIRST, SECOND)
        self.build()
        other.write_bytes(other.read_bytes().replace(b"marker", b"change"))
        self.assertEqual(self.ask(), {"result": "STALE"})
        self.build()
        other.unlink()
        self.assertEqual(self.ask(), {"result": "STALE"})

    def test_policy_binding_and_zone_isolation(self):
        self.note(SECOND, "Outside", "Project One")
        self.build()
        self.assertEqual(self.ask("Project One")["path"], FIRST)
        self.assertEqual(self.ask("Outside"), {"result": "NOT_FOUND"})
        self.assertNotIn("Outside", self.index.read_text(encoding="utf-8"))
        self.assertEqual(bq.query(self.vault, "wrong", "Acme"), {"result": "BLOCKED"})
        self.grant(SECOND)
        self.assertEqual(self.ask(), {"result": "STALE"})
        (self.cache / bq.POLICY).unlink()
        self.assertEqual(self.ask(rebuild=True), {"result": "BLOCKED"})

    def test_excluded_directories_even_if_policy_lists_them(self):
        for directory in sorted(bq.bv.EXCLUDED_DIRS | {"Intake", ".hidden", "_private"}):
            for base in ("", "projects/nested/"):
                with self.subTest(directory=directory, base=base):
                    path = base + directory + "/other.md"
                    self.note(path, "Other", "Two")
                    self.grant(path)
                    self.assertEqual(self.ask("Other", rebuild=True), {"result": "BLOCKED"})
        self.grant("projects/../projects/alpha.md")
        self.assertEqual(self.ask(rebuild=True), {"result": "BLOCKED"})

    def test_refuse_symlink_file_and_parent(self):
        target = self.note("raw/copy.md", "Copy", "Other")
        (self.vault / SECOND).symlink_to(target)
        (self.vault / "projects/link").symlink_to(target.parent, target_is_directory=True)
        for path in (SECOND, "projects/link/copy.md"):
            self.grant(path)
            self.assertEqual(self.ask("Copy", rebuild=True), {"result": "BLOCKED"})
        self.assertFalse(self.index.exists())

    def test_sensitive_metadata_and_lookup_are_refused(self):
        self.build()
        before = self.index.read_bytes()
        private = "7" * 12
        self.assertEqual(self.ask(private), {"result": "BLOCKED"})
        self.note(FIRST, "Acme", "One", summary=private)
        self.assertEqual(self.ask(rebuild=True), {"result": "BLOCKED"})
        self.assertEqual(self.index.read_bytes(), before)

    def test_failed_atomic_swap_preserves_index_and_cleans_temp(self):
        self.build()
        before = self.index.read_bytes()
        self.note(FIRST, "Acme", "Updated")
        with mock.patch.object(bq.os, "replace", side_effect=OSError):
            self.assertEqual(self.ask(rebuild=True), {"result": "BLOCKED"})
        self.assertEqual(self.index.read_bytes(), before)
        self.assertEqual(set(self.cache.iterdir()), {self.index, self.cache / bq.POLICY})

    def test_never_store_cache_in_git_tree_or_vault(self):
        repo = self.cache.parent / "repo"
        (repo / ".git").mkdir(parents=True)
        for base in (self.vault, repo):
            store = base / "private"
            store.mkdir(mode=0o700)
            self.grant(FIRST, store=store)
            with mock.patch.dict(os.environ, {"BRAIN_QUERY_HOME": str(store)}):
                self.assertEqual(self.ask(rebuild=True), {"result": "BLOCKED"})
            self.assertFalse((store / bq.INDEX).exists())

    def test_cli_result_codes(self):
        args = ["--vault", str(self.vault), "--zone", "studio"]
        for tail, code, label in [(["--rebuild"], 0, "INDEXED"), ([FIRST], 0, "FOUND"),
                                  (["Absent"], 1, "NOT_FOUND"), (["../raw"], 1, "BLOCKED")]:
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(bq.main(args + tail), code)
            self.assertEqual(json.loads(out.getvalue())["result"], label)
        error = io.StringIO()
        with redirect_stderr(error), self.assertRaises(SystemExit) as raised:
            bq.main(args)
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(json.loads(error.getvalue()), {"result": "BLOCKED"})

    def test_record_tamper_and_path_alias(self):
        self.note(FIRST, "Acme", SECOND)
        self.build()
        self.assertEqual(self.ask(SECOND), {"result": "NOT_FOUND"})
        cache = json.loads(self.index.read_text())
        cache["records"][0]["status"] = "done"
        self.index.write_text(json.dumps(cache))
        self.assertEqual(self.ask(), {"result": "STALE"})

    def test_invalid_type_and_date(self):
        for field, value in (("type", "Redirect"), ("type", "null"),
                             ("evidence_as_of", "2026-W01-2"), ("category", "research")):
            file = self.note(FIRST, "Acme", "One")
            lines = [f"{field}: {value}" if line.startswith(field + ":") else line
                     for line in file.read_text().splitlines()]
            file.write_text("\n".join(lines))
            self.assertEqual(self.ask(rebuild=True), {"result": "BLOCKED"})

    def test_no_hard_links(self):
        source = self.note("raw/pointer.md", "Outside", "Other")
        os.link(source, self.vault / SECOND)
        self.grant(SECOND)
        self.assertEqual(self.ask("Other", rebuild=True), {"result": "BLOCKED"})

    def test_refuse_contacts_addresses_and_sensitive_assignments(self):
        for marker in ("Alex" + chr(64) + ".".join(("example", "test")),
                       ".".join(map(str, [192, 0, 2, 17])),
                       "secret" + "=" + "x" * 12):
            self.note(FIRST, "Acme", "One", summary=marker)
            self.assertEqual(self.ask(rebuild=True), {"result": "BLOCKED"})
        self.assertFalse(self.index.exists())

    def test_policy_permissions_and_untrusted_store(self):
        policy = self.cache / bq.POLICY
        policy.chmod(0o644)
        self.assertEqual(self.ask(rebuild=True), {"result": "BLOCKED"})
        policy.chmod(0o600)
        self.cache.chmod(0o755)
        self.assertEqual(self.ask(rebuild=True), {"result": "BLOCKED"})
        self.cache.chmod(0o700)
        with mock.patch.dict(os.environ, {"BRAIN_QUERY_HOME": ""}):
            self.assertEqual(self.ask(rebuild=True), {"result": "BLOCKED"})
        self.assertFalse(self.index.exists())

    def test_dotted_tech_names_round_trip_as_names_and_paths(self):
        runtime = ".".join(("Node", "js"))
        product = ".".join(("x", "ai"))
        path = f"projects/{product}.md"
        self.note(path, f"{runtime} guide for {product}", product, summary="Release notes")
        self.note(SECOND, runtime, ".".join(("Acme", "app", "js")))
        self.grant(path, SECOND)
        self.build()
        for term in (path, product, f"{runtime} guide for {product}"):
            self.assertEqual(self.ask(term)["path"], path)
        self.assertEqual(self.ask(runtime.upper())["path"], SECOND)
        self.assertEqual(self.ask(".".join(("acme", "app", "js")))["path"], SECOND)

    def test_dotted_names_do_not_relax_privacy_or_url_guards(self):
        domain = ".".join(("example", "test"))
        for text in ("https" + "://" + domain, "//" + domain, "www." + domain,
                     domain + "/page", domain + "?q=1", domain + "#part", domain + ":443",
                     ".".join(("acme", "local")), "Alex" + chr(64) + domain,
                     ".".join(map(str, (192, 0, 2, 9))), "secret" + "=" + "x" * 12,
                     "[[private]]", "[label](" + domain + ")"):
            self.note(FIRST, text, "One")
            self.assertEqual(self.ask(rebuild=True), {"result": "BLOCKED"})
            self.note(FIRST, "Acme", text)
            self.assertEqual(self.ask(rebuild=True), {"result": "BLOCKED"})
        self.note(FIRST, "Acme", "One", summary=domain)
        self.assertEqual(self.ask(rebuild=True), {"result": "BLOCKED"})
        self.assertFalse(self.index.exists())

    def run_rebuild(self, *extra, zone="studio"):
        argv = ["--vault", str(self.vault), "--zone", zone, "--rebuild", *extra]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = bq.main(argv)
        return code, json.loads(out.getvalue()), err.getvalue()

    def test_diagnose_only_safe_relative_path_and_code_on_stderr(self):
        self.build()
        before = self.index.read_bytes()
        self.grant(FIRST, SECOND)
        self.note(SECOND, "Do not echo", "Unpublished", summary="5" * 12)
        self.assertEqual(self.run_rebuild(), (1, {"result": "BLOCKED"}, ""))
        code, out, err = self.run_rebuild("--diagnose")
        self.assertEqual((code, out), (1, {"result": "BLOCKED"}))
        self.assertEqual(json.loads(err), {"path": SECOND, "reason_code": "PRIVATE_METADATA"})
        self.assertEqual(self.index.read_bytes(), before)
        self.note(SECOND, "Other", "Two")
        self.assertEqual(self.run_rebuild("--diagnose"),
                         (0, {"result": "INDEXED", "count": 2}, ""))

    def test_diagnose_omits_failed_policy_and_dangerous_paths(self):
        code, out, err = self.run_rebuild("--diagnose", zone="other")
        self.assertEqual((code, out), (1, {"result": "BLOCKED"}))
        self.assertEqual(json.loads(err), {"path": None, "reason_code": "ACCESS_DENIED"})
        self.grant("projects/" + "9" * 12 + ".md")
        code, out, err = self.run_rebuild("--diagnose")
        self.assertEqual((code, out), (1, {"result": "BLOCKED"}))
        self.assertEqual(json.loads(err), {"path": None, "reason_code": "PRIVATE_METADATA"})

    def test_diagnose_never_shows_parser_details_or_lookup_data(self):
        (self.vault / FIRST).write_bytes(b"---\nprivate marker: [\n---\nBody marker\n")
        code, out, err = self.run_rebuild("--diagnose")
        self.assertEqual((code, out), (1, {"result": "BLOCKED"}))
        self.assertEqual(json.loads(err), {"path": FIRST, "reason_code": "INVALID_FRONTMATTER"})
        for extra in ([], ["--rebuild"]):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err), self.assertRaises(SystemExit) as exc:
                bq.main(["--vault", str(self.vault), "--zone", "studio",
                         *extra, "--diagnose", "Acme"])
            self.assertEqual(exc.exception.code, 2)
            self.assertEqual(out.getvalue(), "")
            self.assertEqual(json.loads(err.getvalue()), {"result": "BLOCKED"})
