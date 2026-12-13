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
HEADING_RE = re.compile(r"^ {0,3}#{1,6}[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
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
    """The lines outside fenced code blocks."""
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
        out.append(line)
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


def _destination(line: str, i: int) -> tuple[str | None, int]:
    """(destination, index after the closing ')') of the inline link tail starting at
    line[i] (right after '](') as CommonMark reads it: a <...> destination, or one with
    escapes and balanced parentheses, then an optional "...", '...' or (...) title;
    (None, i) when the ')' is not on this line."""
    n = len(line)
    while i < n and line[i] in " \t":
        i += 1
    start = i
    if i < n and line[i] == "<":
        end = line.find(">", i)
        if end < 0:
            return None, start
        dest, i = line[i + 1:end], end + 1
    else:
        depth = 0
        while i < n and line[i] not in " \t" and not (line[i] == ")" and not depth):
            depth += {"(": 1, ")": -1}.get(line[i], 0)
            i += 2 if line[i] == "\\" else 1
        dest = line[start:i]
    while i < n and line[i] in " \t":
        i += 1
    if i < n and line[i] in "\"'(":
        end = line.find(")" if line[i] == "(" else line[i], i + 1)
        i = n if end < 0 else end + 1
        while i < n and line[i] in " \t":
            i += 1
    return (dest, i + 1) if i < n and line[i] == ")" else (None, start)


def line_links(line: str) -> list[str]:
    """Inline link destinations of one line, read left to right: a backtick run opens a
    code span that closes at the next run of the same length (so a link inside a span
    is code), and a '](' is a link only after an unescaped '['."""
    out, i, n, openers = [], 0, len(line), 0
    while i < n:
        c = line[i]
        if c == "\\":
            i += 2
        elif c == "`":
            run = re.match(r"`+", line[i:]).group()
            close = re.compile(r"(?<!`)" + run + r"(?!`)").search(line, i + len(run))
            i = close.end() if close else i + len(run)
        elif c == "[":
            openers += 1
            i += 1
        elif c == "]" and openers:
            openers -= 1
            dest, end = _destination(line, i + 2) if line.startswith("](", i) else (None, 0)
            if dest is not None:
                out.append(dest)
            i = max(end, i + 1)
        else:
            i += 1
    return out


def links(path: Path) -> list[str]:
    return [dest for line in prose_lines(path.read_text(encoding="utf-8"))
            for dest in line_links(line)]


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

    def test_links_are_read_left_to_right(self):
        """The sample docs/proposal-spec.md once had: single backticks pairing across two
        examples left a real link whose destination is a(b)c` (no such file)."""
        old_sample = ("a link destination (`[x](a`b)`, also with balanced parentheses as in"
                      " `[x](a(b)c`)`, a `<...>` destination)")
        self.assertEqual(line_links(old_sample), ["a(b)c`"])
        self.assertEqual(line_links("``[x](a`b)`` and [y](<c d.md> \"t\") [z](e(f).md)"),
                         ["c d.md", "e(f).md"])
        self.assertEqual(line_links("\\[a](b.md) and ` [c](d.md) `"), [])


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


AGENT = "# brain-sync-agent.sh"
PUBLISHER = "# brain-sync-publisher.sh"
RECOVER = "# on the agent machine: the publisher's version wins"


def doc_script(marker: str) -> str:
    """The ```sh block of docs/setup-git-sync.md holding marker, exactly as shown there
    (the indentation of a block inside a list item removed)."""
    text = (ROOT / "docs" / "setup-git-sync.md").read_text(encoding="utf-8")
    for m in re.finditer(r"^( *)```sh\n(.*?)^\1```", text, re.S | re.M):
        body = "".join(line[len(m.group(1)):] for line in m.group(2).splitlines(True))
        if marker in body:
            return body
    raise AssertionError(f"no sh block with {marker!r}")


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

    def run_doc(self, marker: str, clone: Path, check: bool = True):
        """Run a script from the git guide with sh, as the machine of clone: $HOME is the
        folder holding that clone (my-brain) and the tools checkout (shared-brain, a
        symlink to this repo); the identity is given as the env form of -c."""
        script = self.base / "doc-script.sh"
        script.write_text(doc_script(marker), encoding="utf-8")
        home = clone.parent
        if not (home / "shared-brain").exists():
            os.symlink(ROOT, home / "shared-brain")
        name = "Alex" if clone == self.a else "Sam"
        pairs = [("commit.gpgsign", "false"), ("core.hooksPath", str(self.base / "no-hooks")),
                 ("user.name", name), ("user.email", name.lower() + AT + "example.test")]
        env = dict(os.environ, HOME=str(home), GIT_CONFIG_COUNT=str(len(pairs)))
        for i, (key, value) in enumerate(pairs):
            env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = key, value
        done = subprocess.run(["sh", str(script)], cwd=self.base, env=env,
                              capture_output=True, text=True, check=False)
        if check:
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done

    def run_agent_script(self) -> None:
        self.run_doc(AGENT, self.b)

    def remote_log(self) -> list[str]:
        return self.git(self.base, "--git-dir", str(self.remote), "log", "--format=%an %s",
                        "main").stdout.splitlines()

    def proposal(self, note: str, pid: str = "acme-launch-signed-off") -> dict:
        """An auto_apply proposal on the publisher machine citing note; returns its op."""
        target = (self.a / PROJECT).read_bytes()
        op = {"op": "append_under_heading", "path": PROJECT,
              "heading": "## Completed and verified",
              "expected_sha256": hashlib.sha256(target).hexdigest(),
              "text": "- 2026-01-16: Launch checklist signed off. (verified_direct, checklist)"}
        (self.a / f"intake/proposals/2026-01-16-{pid}.md").write_text(proposal_text(
            pid, EID_B, note, hashlib.sha256((self.a / note).read_bytes()).hexdigest(), op),
            encoding="utf-8")
        return op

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

        self.git(self.a, "pull", "-q", "--rebase")  # the curator works on what arrived
        self.assertTrue((self.a / note).is_file())
        op = self.proposal(note)
        self.run_doc(PUBLISHER, self.a)  # publish, lint and validate, commit, push

        self.run_agent_script()  # the agent machine pulls on its next run
        for clone in (self.a, self.b):
            with self.subTest(clone=clone.parent.name):
                self.assert_strict(clone)
                self.assertEqual(self.git(clone, "status", "--porcelain").stdout, "")
        receipts = (self.b / bp.RECEIPTS).read_text(encoding="utf-8")
        row = next(line for line in receipts.splitlines() if line.startswith(f"| {EID_B} |"))
        self.assertIn("| applied | acme-launch-signed-off |", row)
        self.assertIn(op["text"], (self.b / PROJECT).read_text(encoding="utf-8"))
        self.assertTrue((self.b / bp.LEDGER).is_file())
        self.assertEqual(self.remote_log()[:2], ["Alex publish: notes, proposals and receipts",
                                                 "Sam intake: new notes"])

    def test_publisher_script_stops_before_pushing_a_problem(self):
        start = self.remote_log()
        email = "sam.ops" + AT + "acme-mail.example"
        leak = ("---\ntitle: Contacts\ndate: 2026-01-16\ntype: project\n"
                "category: projects\n---\n\n# Contacts\n\nWrite to " + email + ".\n")
        (self.a / "projects" / "contacts.md").write_text(leak, encoding="utf-8")
        done = self.run_doc(PUBLISHER, self.a, check=False)  # the lint stops it
        self.assertEqual(done.returncode, 1)
        self.assertIn("privacy-email-address", done.stdout)
        self.assertNotIn(email, done.stdout + done.stderr)
        self.assertEqual(self.remote_log(), start)
        (self.a / "projects" / "contacts.md").unlink()
        self.git(self.a, "reset", "-q")

        bad = self.a / "intake" / "proposals" / "2026-01-16-acme-broken.md"
        bad.write_text("---\nstatus: pending\n---\n\nNot a proposal.\n", encoding="utf-8")
        done = self.run_doc(PUBLISHER, self.a, check=False)  # brain_publish.py exits 1
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.remote_log(), start)
        self.assertEqual(self.git(self.a, "log", "--format=%s").stdout.splitlines(),
                         ["Start the shared-brain vault"])

    def test_publisher_refuses_unscanned_attachments(self):
        start = self.remote_log()
        head = self.git(self.a, "rev-parse", "HEAD").stdout
        for content in (b"Acme\x00diagram", b"x" * (bv.MAX_FILE_BYTES + 1)):
            with self.subTest(size=len(content)):
                (self.a / "diagram.bin").write_bytes(content)
                done = self.run_doc(PUBLISHER, self.a, check=False)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("skipped 1", done.stderr)
                self.assertEqual(self.git(self.a, "rev-parse", "HEAD").stdout, head)
                self.assertEqual(self.remote_log(), start)
                self.git(self.a, "restore", "--staged", "diagram.bin")

    def test_publisher_does_not_push_unchecked_local_history(self):
        start = self.remote_log()
        (self.a / "diagram.bin").write_bytes(b"Acme\x00diagram")
        self.git(self.a, "add", "diagram.bin")
        self.git(self.a, "commit", "-q", "-m", "Unreviewed attachment")
        done = self.run_doc(PUBLISHER, self.a, check=False)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("unpushed commits", done.stderr)
        self.assertEqual(self.remote_log(), start)

    def test_agent_refuses_a_filtered_commit_even_when_git_reports_a_clean_tree(self):
        start = self.remote_log()
        note = self.intake(self.b, EID_B, "coder")
        (self.b / ".git/info/attributes").write_text(note + " filter=acme\n", encoding="utf-8")
        self.git(self.b, "config", "filter.acme.clean", "cat; printf '\\000'")
        self.git(self.b, "add", note)
        self.git(self.b, "commit", "-qm", "intake: local note")
        self.assertIn("\x00", self.git(self.b, "show", "HEAD:" + note).stdout)
        self.assertNotIn(b"\x00", (self.b / note).read_bytes())
        self.assertEqual(self.git(self.b, "status", "--porcelain").stdout, "")
        done = self.run_doc(AGENT, self.b, check=False)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("differs from the committed bytes", done.stderr)
        self.assertEqual(self.remote_log(), start)

    def test_scripts_do_not_push_local_tags_with_the_checked_commit(self):
        for marker, clone, eid in ((AGENT, self.b, EID_B), (PUBLISHER, self.a, EID_A)):
            with self.subTest(marker=marker):
                self.git(clone, "config", "push.followTags", "true")
                self.git(clone, "tag", "-a", "local", "-m", "Local annotation")
                note = self.intake(clone, eid, "coder")
                self.run_doc(marker, clone)
                self.git(self.remote, "show", "main:" + note)
                self.assertEqual(self.git(self.remote, "tag", "--list").stdout, "")

    def test_history_read_errors_stop_the_agent(self):
        start = self.remote_log()
        self.intake(self.b, EID_A, "coder")
        self.git(self.b, "add", "intake")
        self.git(self.b, "commit", "-qm", "intake: new notes")
        wrapper = self.base / "git"
        wrapper.write_text('#!/bin/sh\n[ "$1" != "$FAIL_COMMAND" ] || exit 2\n'
                           'exec "$REAL_GIT" "$@"\n', encoding="utf-8")
        wrapper.chmod(0o700)
        for command in ("rev-parse", "rev-list", "log"):
            with self.subTest(command=command), mock.patch.dict(
                os.environ, PATH=str(self.base) + os.pathsep + os.environ["PATH"],
                REAL_GIT=GIT, FAIL_COMMAND=command
            ):
                done = self.run_doc(AGENT, self.b, check=False)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("brain-sync: refusing:", done.stderr)
                self.assertEqual(self.remote_log(), start)

    def test_history_read_errors_stop_the_publisher(self):
        # Issue #5 item 8: a failed history read stops the publisher script with a
        # brain-sync message before the push, never as matching history.
        start = self.remote_log()
        self.intake(self.a, EID_A, "coder")  # something to publish and commit
        wrapper = self.base / "git"
        wrapper.write_text('#!/bin/sh\n[ "$1" != "$FAIL_COMMAND" ] || exit 2\n'
                           'exec "$REAL_GIT" "$@"\n', encoding="utf-8")
        wrapper.chmod(0o700)
        for command, why in (("rev-parse", "cannot read the upstream branch"),
                             ("rev-list", "cannot check the commit's history")):
            with self.subTest(command=command), mock.patch.dict(
                os.environ, PATH=str(self.base) + os.pathsep + os.environ["PATH"],
                REAL_GIT=GIT, FAIL_COMMAND=command
            ):
                done = self.run_doc(PUBLISHER, self.a, check=False)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(f"brain-sync: {why}; nothing pushed", done.stderr)
                self.assertEqual(self.remote_log(), start)

    def test_scripts_never_commit_a_staged_file_the_privacy_hook_skips(self):
        # Issue #5 item 7: a privacy hook lints staged files but skips a binary one; the
        # scripts lint the staged files with --fail-on-skip before committing, so such a
        # file stops them with nothing committed (it stays staged) and nothing pushed.
        hook = self.base / "no-hooks" / "pre-commit"
        hook.write_text('#!/bin/sh\nexec python3 "$LINT" --root "$(git rev-parse'
                        ' --show-toplevel)" --staged\n', encoding="utf-8")
        hook.chmod(0o700)
        os.environ["LINT"] = str(ROOT / "tools" / "brain_lint_privacy.py")
        start = self.remote_log()
        cases = ((AGENT, self.b, "intake/2026-01-15-" + EID_B + "-coder.md"),
                 (PUBLISHER, self.a, "diagram.bin"))
        for marker, clone, name in cases:
            with self.subTest(marker=marker):
                if marker == AGENT:
                    note = self.intake(clone, EID_B, "coder")
                    with open(clone / note, "a", encoding="utf-8") as f:
                        f.write("- Binary\x00tail. (reported_claim, chat)\n")
                else:
                    self.intake(clone, EID_A, "coder")
                    (clone / name).write_bytes(b"Acme\x00diagram")
                head = self.git(clone, "rev-parse", "HEAD").stdout
                self.git(clone, "add", "--", name)
                hooked = subprocess.run(["sh", str(hook)], cwd=clone, capture_output=True,
                                        text=True, check=False)
                self.assertEqual(hooked.returncode, 0, hooked.stderr)  # the hook skips it
                self.assertIn("skipped 1", hooked.stderr)
                if marker == PUBLISHER:  # its own `git pull` needs a clean index first
                    self.git(clone, "restore", "--staged", "--", name)
                done = self.run_doc(marker, clone, check=False)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("skipped 1", done.stderr)
                self.assertEqual(self.git(clone, "rev-parse", "HEAD").stdout, head)
                staged = self.git(clone, "diff", "--cached", "--name-only").stdout.split()
                self.assertIn(name, staged)
                self.assertEqual(self.remote_log(), start)

    def test_commit_hook_cannot_add_unscanned_files_to_a_push(self):
        start = self.remote_log()
        hook = self.base / "no-hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\nprintf 'Acme\\000diagram' > diagram.bin\n"
                        "git add -- diagram.bin\n", encoding="utf-8")
        hook.chmod(0o700)
        for marker, clone in ((AGENT, self.b), (PUBLISHER, self.a)):
            with self.subTest(marker=marker):
                self.intake(clone, EID_A, "coder")
                done = self.run_doc(marker, clone, check=False)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("scanned tree", done.stderr)
                self.assertEqual(self.remote_log(), start)
                retry = self.run_doc(marker, clone, check=False)
                self.assertNotEqual(retry.returncode, 0)
                self.assertEqual(self.remote_log(), start)

    def test_agent_checks_event_ids_after_rebase_and_on_retry(self):
        original = self.intake(self.a, EID_A, "coder")
        retry = self.intake(self.b, EID_A, "scheduler")
        self.assert_strict(self.a)
        self.assert_strict(self.b)
        self.run_doc(AGENT, self.a)
        start = self.remote_log()
        for attempt in range(2):
            with self.subTest(attempt=attempt):
                done = self.run_doc(AGENT, self.b, check=False)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("duplicate-event-id", done.stderr)
                self.assertEqual(self.remote_log(), start)
                self.assertTrue((self.b / original).is_file())
                self.assertTrue((self.b / retry).is_file())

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

    def assert_agent_refuses(self, why: str) -> None:
        start = self.remote_log()
        done = self.run_doc(AGENT, self.b, check=False)
        self.assertEqual(done.returncode, 1)
        self.assertIn("brain-sync: refusing: " + why, done.stderr)
        self.assertEqual(self.git(self.b, "log", "--format=%s").stdout.splitlines(),
                         ["Start the shared-brain vault"])
        self.assertEqual(self.remote_log(), start)
        self.assertFalse((self.base / "tmp" / "brain-sync-agent.lock").exists())

    def test_agent_script_refuses_anything_but_new_intake_notes(self):
        cases = {
            "edited": lambda: (self.b / "intake" / "README.md").write_text("changed\n"),
            "not a note name": lambda: (self.b / "intake" / "notes.md").write_text("# x\n"),
            "a proposal": lambda: (self.b / "intake" / "proposals" / "2026-01-16-x.md"
                                   ).write_text("# x\n"),
            "a symlink": lambda: os.symlink(
                "README.md", self.b / "intake" / f"2026-01-15-{EID_A}-coder.md"),
        }
        with open(self.b / PROJECT, "a", encoding="utf-8") as f:
            f.write("\nEdited on an agent machine.\n")  # not staged: never committed
        for name, make in cases.items():
            with self.subTest(case=name):
                make()
                self.assert_agent_refuses("something other than new intake notes")
                self.git(self.b, "reset", "-q")
                self.git(self.b, "checkout", "-q", "--", "intake/")
                self.git(self.b, "clean", "-qfd", "--", "intake/")

    def test_agent_script_refuses_a_note_with_a_private_value(self):
        note = self.b / self.intake(self.b, EID_B, "coder")
        with open(note, "a", encoding="utf-8") as f:  # edited by hand after the writer
            f.write("- Ask sam.ops" + AT + "acme-mail.example. (reported_claim, chat)\n")
        self.assert_agent_refuses(note.relative_to(self.b).as_posix()
                                  + " does not pass the validator")

    def test_conflict_recovery_keeps_the_publishers_version_and_new_notes(self):
        note = self.intake(self.b, EID_B, "coder")
        with open(self.b / PROJECT, "a", encoding="utf-8") as f:
            f.write("\nEdited on an agent machine.\n")
        self.git(self.b, "add", "-A")
        self.git(self.b, "commit", "-q", "-m", "a commit an agent should never make")
        with open(self.a / PROJECT, "a", encoding="utf-8") as f:
            f.write("\nPublished on the publisher machine.\n")
        self.git(self.a, "commit", "-q", "-am", "publish: notes, proposals and receipts")
        self.git(self.a, "push", "-q")
        self.assertNotEqual(self.git(self.b, "pull", "-q", "--rebase", check=False).returncode,
                            0)  # the conflict

        self.run_doc(RECOVER, self.b)
        self.assertEqual((self.b / PROJECT).read_bytes(), (self.a / PROJECT).read_bytes())
        self.assertTrue((self.b / note).is_file())
        self.run_agent_script()
        self.git(self.a, "pull", "-q", "--rebase")
        self.assertTrue((self.a / note).is_file())
        self.assertEqual(self.remote_log()[0], "Sam intake: new notes")
        for clone in (self.a, self.b):
            with self.subTest(clone=clone.parent.name):
                self.assert_strict(clone)
                self.assertEqual(self.git(clone, "status", "--porcelain").stdout, "")


if __name__ == "__main__":
    unittest.main()
