"""Docs and sync: every relative Markdown link resolves, no build-slice scaffolding is
left in user-facing docs, and the git-sync guide works end to end against a local bare
repository (temp folders only: no network, no hooks, no global or system git config, a
fake identity per clone). Fake data only; the identities are built at runtime."""

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

import _util  # noqa: F401
import brain_lint_privacy as blp
import brain_new_intake as bni
import brain_publish as bp
import brain_validate as bv

ROOT = Path(__file__).resolve().parent.parent
GIT = shutil.which("git")
POSIX = os.name != "nt"
AT = "@"
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".venv",
             "venv", "node_modules"}
USER_DOCS = ["README.md", "AGENTS.md", "CONTRIBUTING.md", "docs", "vault-template", "skill",
             "curator"]
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
LINK_RE = re.compile(r"!?\[[^\]\n]*\]\(\s*(<[^>\n]*>|(?:[^()\s]|\([^()\s]*\))+)"
                     r"(?:\s+\"[^\"\n]*\")?\s*\)")
HEADING_RE = re.compile(r"^ {0,3}#{1,6}[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
CODE_RE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")
SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
GITIGNORE = [".obsidian/workspace*", ".obsidian/cache", ".trash/", ".tmp-*", ".DS_Store",
             ".brain-privacy-deny.local"]
PROJECT = "projects/example-acme-website.md"
EID_B = "2b6d8f10-4c3e-4a5b-9d7e-1f2a3b4c5d6e"
EID_A = "3c7e9a21-5d4f-4b6c-8e8f-2a3b4c5d6e7f"


def md_files() -> list[Path]:
    """Every Markdown file in the repo, skipping .git, caches and pr1-* folders."""
    out = []
    for folder, dirs, files in os.walk(ROOT):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("pr1-"))
        out += [Path(folder, f) for f in sorted(files) if f.endswith(".md")]
    return out


def prose_lines(text: str) -> list[str]:
    """The lines outside fenced code blocks, with inline code spans blanked."""
    out, fence = [], None
    for line in text.splitlines():
        m = FENCE_RE.match(line)
        if fence is None and m:
            fence = m.group(1)
            continue
        if fence is not None:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                fence = None
            continue
        out.append(CODE_RE.sub("`code`", line))
    return out


def slug(heading: str) -> str:
    """GitHub's heading anchor: formatting dropped, lowercase, punctuation but '-' and
    '_' removed, spaces to '-'."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    text = text.replace("`", "").replace("*", "").strip().lower()
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def anchors(path: Path) -> set[str]:
    seen: dict[str, int] = {}
    for line in prose_lines(path.read_text(encoding="utf-8")):
        m = HEADING_RE.match(line)
        if m:
            base = slug(m.group(1))
            n = seen.get(base, 0)
            seen[base] = n + 1
            seen.setdefault(base if not n else f"{base}-{n}", 1)
    return set(seen)


def links(path: Path) -> list[str]:
    return [m.group(1).strip("<>") for line in prose_lines(path.read_text(encoding="utf-8"))
            for m in LINK_RE.finditer(line)]


class DocLinkTests(unittest.TestCase):
    def test_every_relative_link_and_anchor_resolves(self):
        files = md_files()
        self.assertGreater(len(files), 30)
        checked = 0
        for path in files:
            for target in links(path):
                if SCHEME_RE.match(target):
                    continue  # http(s), mailto and other absolute URLs are not checked
                rel, _, anchor = target.partition("#")
                dest = (path.parent / urllib.parse.unquote(rel)).resolve() if rel else path
                where = f"{path.relative_to(ROOT).as_posix()} -> {target}"
                with self.subTest(link=where):
                    checked += 1
                    self.assertTrue(dest.exists(), "missing target")
                    if anchor and dest.suffix == ".md" and ROOT in dest.parents:
                        self.assertIn(anchor, anchors(dest), "missing anchor")
        self.assertGreater(checked, 40)

    def test_slug_matches_github(self):
        self.assertEqual(slug("Creating a note with `brain_new_intake.py`"),
                         "creating-a-note-with-brain_new_intakepy")
        self.assertEqual(slug("Roles: one publisher, many create-only writers"),
                         "roles-one-publisher-many-create-only-writers")
        self.assertIn("privacy-lint", anchors(ROOT / "docs" / "privacy.md"))

    def test_broken_links_are_caught(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp, "a.md")
            page.write_text("# Top\n\n[ok](#top) [gone](b.md) `[code](c.md)`\n\n"
                            "```\n[fenced](d.md)\n```\n", encoding="utf-8")
            self.assertEqual(links(page), ["#top", "b.md"])
            self.assertEqual(anchors(page), {"top"})


class PrePublicTests(unittest.TestCase):
    def test_no_build_slice_scaffolding_in_user_facing_docs(self):
        pattern = re.compile(r"\bslice ?[0-9]", re.IGNORECASE)
        for name in USER_DOCS:
            base = ROOT / name
            for path in [base] if base.is_file() else sorted(base.rglob("*.md")):
                with self.subTest(path=path.relative_to(ROOT).as_posix()):
                    self.assertIsNone(pattern.search(path.read_text(encoding="utf-8")))

    def test_no_how_i_run_it_page(self):
        for folder, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith("pr1-")]
            for name in files:
                self.assertNotEqual(name.casefold(), "how-i-run-it.md", folder)

    def test_obsidian_sync_is_listed_before_git(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        first = readme.index("docs/setup-obsidian-sync.md")
        self.assertLess(first, readme.index("docs/setup-git-sync.md"))
        concepts = (ROOT / "docs" / "concepts.md").read_text(encoding="utf-8")
        self.assertLess(concepts.index("setup-obsidian-sync.md"),
                        concepts.index("setup-git-sync.md"))
        for name in ("setup-obsidian-sync.md", "setup-git-sync.md", "agent-hosts.md"):
            with self.subTest(name=name):
                self.assertIn("docs/" + name, readme)
                self.assertIn("(" + name, concepts)

    def test_guides_keep_the_single_publisher_rule(self):
        for name in ("setup-obsidian-sync.md", "setup-git-sync.md", "agent-hosts.md"):
            text = " ".join((ROOT / "docs" / name).read_text(encoding="utf-8").split())
            with self.subTest(name=name):
                self.assertRegex(text, r"(?i)one machine owns canonical writes|one publisher")
        git_doc = (ROOT / "docs" / "setup-git-sync.md").read_text(encoding="utf-8")
        self.assertIn("Never force-push", git_doc)
        for pattern in GITIGNORE:
            self.assertIn("'" + pattern + "'", git_doc)


def agent_script() -> str:
    """The agent sync script exactly as docs/setup-git-sync.md shows it."""
    text = (ROOT / "docs" / "setup-git-sync.md").read_text(encoding="utf-8")
    return re.search(r"```sh\n(#!/bin/sh\n# brain-sync-agent\.sh.*?)```", text, re.S).group(1)


def proposal_text(pid: str, eid: str, intake_rel: str, intake_sha: str, op: dict) -> str:
    """An auto_apply proposal in the format of examples/vault-sample (one source)."""
    return (f"---\nschema_version: 1\nproposal_id: {pid}\n"
            'created_at: "2026-01-16T07:30:00+00:00"\ncreated_by: curator\n'
            "mode: auto_apply\nstatus: pending\nsource_events:\n"
            f"  - event_id: {eid}\n    intake_path: {intake_rel}\n"
            f'    source_sha256: "{intake_sha}"\n---\n\n# Proposal: {pid}\n\n'
            "## Claims & Provenance\n\n"
            "| claim | verification | source | learned_on | true_as_of | quote | disposition |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n"
            f"| Launch checklist signed off | verified_direct | {intake_rel} | 2026-01-15 |"
            ' 2026-01-15 | "signed off" | apply |\n\n## Operations\n\n```json\n'
            + json.dumps({"operations": [op]}, indent=1) + "\n```\n")


def quiet(fn, argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = fn(argv)
    return code, out.getvalue() + err.getvalue()


@unittest.skipUnless(GIT and POSIX and shutil.which("sh") and bv.DIR_FD_WALK
                     and bp.fcntl is not None, "needs git, sh and a POSIX system")
class GitSyncTests(unittest.TestCase):
    """docs/setup-git-sync.md on a local bare remote: B is an agent machine, A the
    publisher machine."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(os.path.realpath(tmp.name))
        hooks = self.base / "no-hooks"
        hooks.mkdir()
        (self.base / "tmp").mkdir()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for key in [k for k in os.environ if k.startswith("GIT_")]:
            del os.environ[key]
        os.environ.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                           "GIT_TERMINAL_PROMPT": "0", "HOME": str(self.base / "home"),
                           "TMPDIR": str(self.base / "tmp")})
        self.common = ["-c", "commit.gpgsign=false", "-c", f"core.hooksPath={hooks}",
                       "-c", "init.defaultBranch=main", "-c", "protocol.file.allow=always"]
        self.a = self.base / "publisher" / "my-brain"
        self.b = self.base / "home" / "my-brain"  # $HOME/my-brain, as the agent script uses
        self.remote = self.base / "remote.git"
        self.git(self.base, "init", "-q", "--bare", str(self.remote))
        seed = self.base / "seed"
        shutil.copytree(ROOT / "vault-template", seed)
        (seed / ".gitignore").write_text("".join(p + "\n" for p in GITIGNORE), encoding="utf-8")
        self.git(seed, "init", "-q")
        self.git(seed, "add", "-A")
        self.git(seed, "commit", "-q", "-m", "Start the shared-brain vault")
        self.git(seed, "push", "-q", str(self.remote), "HEAD:main")
        for clone in (self.a, self.b):
            clone.parent.mkdir(parents=True, exist_ok=True)
            self.git(self.base, "clone", "-q", str(self.remote), str(clone))

    def identity(self, clone: Path) -> list[str]:
        name = "Alex" if clone == self.a else "Sam"
        return ["-c", f"user.name={name}", "-c", f"user.email={name.lower()}{AT}example.test"]

    def git(self, cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        done = subprocess.run(["git", *self.common, *self.identity(cwd), *args], cwd=cwd,
                              capture_output=True, text=True, check=False)
        if check:
            self.assertEqual(done.returncode, 0, done.stderr)
        return done

    def run_agent_script(self) -> None:
        script = self.base / "brain-sync-agent.sh"
        script.write_text(agent_script(), encoding="utf-8")
        pairs = [("commit.gpgsign", "false"), ("core.hooksPath", str(self.base / "no-hooks")),
                 ("user.name", "Sam"), ("user.email", "sam" + AT + "example.test")]
        env = dict(os.environ, GIT_CONFIG_COUNT=str(len(pairs)))  # the env form of -c
        for i, (key, value) in enumerate(pairs):
            env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = key, value
        done = subprocess.run(["sh", str(script)], cwd=self.base, env=env,
                              capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)

    def intake(self, clone: Path, eid: str, agent: str) -> str:
        code, out = quiet(bni.main, ["--vault", str(clone), "--agent", agent, "--scope",
                                     "projects/example-acme-website", "--source",
                                     "Launch checklist", "--date", "2026-01-15",
                                     "--event-id", eid, "--body",
                                     "- Launch checklist signed off. (verified_direct,"
                                     " launch checklist)"])
        self.assertEqual(code, 0, out)
        return f"intake/2026-01-15-{eid}-{agent}.md"

    def assert_strict(self, clone: Path) -> None:
        code, out = quiet(bv.main, [str(clone), "--strict"])
        self.assertEqual(code, 0, out)

    def test_agent_note_published_and_receipt_back_on_the_agent(self):
        note = self.intake(self.b, EID_B, "coder")
        self.run_agent_script()
        self.run_agent_script()  # nothing new: still clean, nothing committed
        self.assertEqual(self.git(self.b, "status", "--porcelain").stdout, "")

        self.git(self.a, "pull", "-q", "--rebase")
        self.assertTrue((self.a / note).is_file())
        self.assert_strict(self.a)
        target = (self.a / PROJECT).read_bytes()
        op = {"op": "append_under_heading", "path": PROJECT,
              "heading": "## Completed and verified", "expected_sha256": None,
              "text": "- 2026-01-16: Launch checklist signed off. (verified_direct, checklist)"}
        op["expected_sha256"] = hashlib.sha256(target).hexdigest()
        rel = "intake/proposals/2026-01-16-acme-launch-signed-off.md"
        (self.a / rel).write_text(proposal_text(
            "acme-launch-signed-off", EID_B, note,
            hashlib.sha256((self.a / note).read_bytes()).hexdigest(), op), encoding="utf-8")
        code, out = quiet(bp.main, ["--vault", str(self.a), "--json"])
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out.split("\nbrain_publish")[0])["counts"]["applied"], 1)
        self.assertEqual(quiet(blp.main, ["--root", str(self.a)])[0], 0)
        self.git(self.a, "add", "-A")
        self.git(self.a, "commit", "-q", "-m", "publish: notes, proposals and receipts")
        self.git(self.a, "push", "-q")

        self.run_agent_script()  # the agent machine pulls on its next run
        for clone in (self.a, self.b):
            with self.subTest(clone=clone.parent.name):
                self.assert_strict(clone)
        receipts = (self.b / bp.RECEIPTS).read_text(encoding="utf-8")
        row = next(line for line in receipts.splitlines() if line.startswith(f"| {EID_B} |"))
        self.assertIn("| applied | acme-launch-signed-off |", row)
        self.assertIn(op["text"], (self.b / PROJECT).read_text(encoding="utf-8"))
        self.assertTrue((self.b / bp.LEDGER).is_file())
        log = self.git(self.b, "log", "--format=%an %s").stdout.splitlines()
        self.assertEqual(log[:2], ["Alex publish: notes, proposals and receipts",
                                   "Sam intake: new notes"])

    def test_concurrent_intake_never_conflicts(self):
        notes = {self.a: self.intake(self.a, EID_A, "scheduler"),
                 self.b: self.intake(self.b, EID_B, "coder")}
        for clone, _note in notes.items():
            self.git(clone, "add", "--", "intake/")
            self.git(clone, "commit", "-q", "-m", "intake: new notes")
        self.git(self.a, "push", "-q")
        self.assertNotEqual(self.git(self.b, "push", "-q", check=False).returncode, 0)
        self.git(self.b, "pull", "-q", "--rebase")  # no conflict: different new files
        self.git(self.b, "push", "-q")
        self.git(self.a, "pull", "-q", "--rebase")
        for clone in (self.a, self.b):
            with self.subTest(clone=clone.parent.name):
                for note in notes.values():
                    self.assertTrue((clone / note).is_file())
                self.assertEqual(self.git(clone, "status", "--porcelain").stdout, "")
                self.assert_strict(clone)

    def test_agent_script_refuses_anything_but_new_intake_notes(self):
        with open(self.b / PROJECT, "a", encoding="utf-8") as f:
            f.write("\nEdited on an agent machine.\n")
        (self.b / "intake" / "README.md").write_text("changed\n", encoding="utf-8")
        script = self.base / "brain-sync-agent.sh"
        script.write_text(agent_script(), encoding="utf-8")
        done = subprocess.run(["sh", str(script)], cwd=self.base, capture_output=True,
                              text=True, check=False)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("refusing", done.stderr)
        self.assertEqual(self.git(self.b, "log", "--format=%s").stdout.splitlines(),
                         ["Start the shared-brain vault"])
        self.assertFalse((self.base / "tmp" / "brain-sync-agent.lock").exists())


if __name__ == "__main__":
    unittest.main()
