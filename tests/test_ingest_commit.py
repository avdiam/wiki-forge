"""Tests for `ingest_commit.py` — the ingestor's one-call close (script audit #8, s142).

Builds a throwaway git repo (project root with `vault/` + `wiki/`) and pins:
created/updated are derived from git, not typed; only the listed paths (plus
index outputs and the raw source) land in the commit, so an unrelated staged
change stays out; the log entry carries the real hash; bad input commits
nothing. The structural gate judges only what the commit would add, and its
rollback restores the listed pages without touching anything else.

Run:  python run_tests.py   (from the tests dir; or run this file directly)
"""

import contextlib
import io
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


def _scripts_dir() -> Path:
    here = Path(__file__).resolve()
    for cand in (here.parents[2] / "wiki-forge" / "scripts", here.parents[1] / "scripts"):
        if cand.is_dir():
            return cand
    raise RuntimeError(f"cannot locate helper-scripts dir from {here}")


SCRIPTS = _scripts_dir()
sys.path.insert(0, str(SCRIPTS))
import ingest_commit  # noqa: E402

PAGE = """---
title: "{title}"
type: {typ}
category: test
summary: "A page."
confidence: 0.6
sources:
  - vault/Clippings/2026-11-16-src.md
last_updated: 2026-11-16
---
# {title}
"""


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          encoding="utf-8", stdin=subprocess.DEVNULL, check=True).stdout


@unittest.skipUnless(shutil.which("git"), "git not on PATH")
class IngestCommitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.wiki = self.root / "wiki"
        (self.wiki / "pages" / "concepts").mkdir(parents=True)
        (self.wiki / "pages" / "sources").mkdir(parents=True)
        (self.wiki / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
        (self.wiki / "log.md").write_text("# Wiki Log\n\n", encoding="utf-8")
        (self.root / "vault" / "Clippings").mkdir(parents=True)
        self.src = self.root / "vault" / "Clippings" / "2026-11-16-src.md"
        self.src.write_text("raw\n", encoding="utf-8")
        self._page("concepts", "old-concept", "Old")
        (self.root / "unrelated.txt").write_text("a\n", encoding="utf-8")
        git(self.root, "init", "-q")
        git(self.root, "config", "user.email", "t@example.com")
        git(self.root, "config", "user.name", "T")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "init")

    def tearDown(self):
        self.tmp.cleanup()

    def _page(self, typ, slug, title):
        p = self.wiki / "pages" / typ / f"{slug}.md"
        p.write_text(PAGE.format(title=title, typ=typ.rstrip("s")), encoding="utf-8")
        return p

    def run_commit(self, *extra):
        return ingest_commit.main([str(self.wiki), "--source", "vault/Clippings/2026-11-16-src.md",
                                   "--title", "Test Source", "--no-lint", "--allow-structural", *extra])

    # ---- structural gate

    def gated(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = ingest_commit.main([str(self.wiki), "--source", "vault/Clippings/2026-11-16-src.md",
                                     "--title", "Test Source", "--no-lint", *extra])
        return rc, out.getvalue()

    def _append(self, path, text):
        path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")

    def _linked_pair(self):
        """A new source page and the existing concept, linking each other: structurally clean."""
        src = self._page("sources", "2026-11-16-src", "Src")
        old = self.wiki / "pages" / "concepts" / "old-concept.md"
        self._append(src, "\n[[old-concept]]\n")
        self._append(old, "\n[[2026-11-16-src]]\n")
        return src, old

    PAIR = ("--paths", "pages/sources/2026-11-16-src.md", "pages/concepts/old-concept.md")

    def test_gate_passes_clean_ingest(self):
        self._linked_pair()
        rc, out = self.gated(*self.PAIR)
        self.assertEqual(rc, 0, out)
        self.assertIn("Structural gate: ok", out)

    def test_auto_marks_commit_and_log(self):
        self._linked_pair()
        self.assertEqual(self.gated(*self.PAIR, "--auto")[0], 0)
        self.assertIn("- Approval: auto", git(self.root, "log", "-1", "--format=%B"))
        self.assertIn("Approval: auto", (self.wiki / "log.md").read_text(encoding="utf-8"))

    def test_user_approved_ingest_has_no_auto_mark(self):
        self._linked_pair()
        self.assertEqual(self.gated(*self.PAIR)[0], 0)
        self.assertNotIn("Approval:", git(self.root, "log", "-1", "--format=%B"))
        self.assertNotIn("Approval:", (self.wiki / "log.md").read_text(encoding="utf-8"))

    def test_gate_blocks_new_broken_link_then_commits_after_fix(self):
        src, _ = self._linked_pair()
        before = git(self.root, "rev-parse", "HEAD")
        self._append(src, "\n[[Old Concept]] and [[nobody]]\n")
        rc, out = self.gated(*self.PAIR)
        self.assertEqual(rc, 4)
        self.assertIn("write [[old-concept|Old Concept]]", out)
        self.assertIn("nobody. Fix: write the name as plain text", out)
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), before)
        self.assertTrue(src.is_file())  # no rollback unless asked
        self.assertFalse((self.wiki / "pages" / "indexes").exists())  # stopped before the index
        src.write_text(src.read_text(encoding="utf-8").replace("[[Old Concept]] and [[nobody]]", "plain"),
                       encoding="utf-8")
        self.assertEqual(self.gated(*self.PAIR, "--rollback")[0], 0)

    def test_gate_ignores_existing_issues_and_unlisted_pages(self):
        self._page("concepts", "legacy", "Legacy")  # an orphan with a broken link, already committed
        self._append(self.wiki / "pages" / "concepts" / "legacy.md", "\n[[gone]]\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "legacy")
        draft = self._page("concepts", "user-draft", "Draft")  # the user's own uncommitted page
        self._append(draft, "\n[[also-gone]]\n")
        self._linked_pair()
        rc, out = self.gated(*self.PAIR)
        self.assertEqual(rc, 0, out)

    def test_gate_compares_items_not_counts(self):
        old = self.wiki / "pages" / "concepts" / "old-concept.md"
        self._append(old, "\n[[gone]]\n")
        git(self.root, "commit", "-qam", "one broken link")
        self._linked_pair()
        old.write_text(old.read_text(encoding="utf-8").replace("[[gone]]", "[[other]]"), encoding="utf-8")
        rc, out = self.gated(*self.PAIR)
        self.assertEqual(rc, 4)
        self.assertIn("-> other.", out)

    def test_gate_catches_page_left_out_of_paths(self):
        src, _ = self._linked_pair()
        self._page("concepts", "forgotten", "Forgotten")
        self._append(src, "\n[[forgotten]]\n")
        rc, out = self.gated(*self.PAIR)
        self.assertEqual(rc, 4)
        self.assertIn("add pages/concepts/forgotten.md to --paths", out)

    def test_gate_blocks_new_orphan_but_not_a_lone_source_page(self):
        self._linked_pair()
        self._page("concepts", "lonely", "Lonely")
        rc, out = self.gated(*self.PAIR, "pages/concepts/lonely.md")
        self.assertEqual(rc, 4)
        self.assertIn("orphans: pages/concepts/lonely.md", out)
        self.assertEqual(self.gated("--paths", "pages/concepts/lonely.md")[0], 0)

    def test_rollback_restores_only_listed_pages_and_keeps_copies(self):
        src, old = self._linked_pair()
        original = git(self.root, "show", "HEAD:wiki/pages/concepts/old-concept.md")
        self._append(src, "\n[[nobody]]\n")
        written = old.read_text(encoding="utf-8")
        draft = self._page("concepts", "user-draft", "Draft")
        (self.root / "unrelated.txt").write_text("b\n", encoding="utf-8")
        rc, out = self.gated(*self.PAIR, "--rollback")
        self.assertEqual(rc, 4)
        self.assertFalse(src.exists())
        self.assertEqual(old.read_text(encoding="utf-8"), original)
        self.assertTrue(draft.is_file())
        self.assertIn("pages/concepts/user-draft.md", out)
        self.assertEqual((self.root / "unrelated.txt").read_text(encoding="utf-8"), "b\n")
        self.assertTrue(self.src.is_file())  # the raw source is never rolled back
        saved = Path(re.search(r"Copies of the 2 listed pages: (.+)", out).group(1).strip())
        self.addCleanup(shutil.rmtree, saved, True)
        self.assertEqual((saved / "pages/concepts/old-concept.md").read_text(encoding="utf-8"), written)
        self.assertIn("[[nobody]]", (saved / "pages/sources/2026-11-16-src.md").read_text(encoding="utf-8"))

    # ---- renames

    def _rename(self, git_mv: bool = False):
        """old-concept -> new-concept, with the linking source page repointed."""
        src, old = self._linked_pair()
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "linked pair")
        new = old.with_name("new-concept.md")
        if git_mv:
            git(self.root, "mv", str(old), str(new))
        else:
            old.rename(new)
        self._append(new, "\nRenamed.\n")
        src.write_text(src.read_text(encoding="utf-8").replace("[[old-concept]]", "[[new-concept]]"), encoding="utf-8")
        return src, old, new

    RENAME = ("--paths", "pages/sources/2026-11-16-src.md", "pages/concepts/new-concept.md",
              "pages/concepts/old-concept.md")

    def test_rename_is_one_commit(self):
        for git_mv in (False, True):
            with self.subTest(git_mv=git_mv):
                self.tearDown()
                self.setUp()
                self._rename(git_mv)
                rc, out = self.gated(*self.RENAME)
                self.assertEqual(rc, 0, out)
                self.assertIn("Created: new-concept\n", out)
                self.assertIn("Updated: 2026-11-16-src\n", out)
                self.assertIn("Removed: old-concept\n", out)
                files = git(self.root, "show", "--no-renames", "--name-status", "--format=", "HEAD").split("\n")
                self.assertIn("D\twiki/pages/concepts/old-concept.md", files)
                self.assertIn("A\twiki/pages/concepts/new-concept.md", files)
                self.assertIn("- Removed: old-concept", git(self.root, "log", "-1", "--format=%B"))
                self.assertIn("Removed: old-concept", (self.wiki / "log.md").read_text(encoding="utf-8"))
                self.assertEqual(git(self.root, "status", "--porcelain", "--", "wiki/pages"), "")

    def test_rename_with_a_leftover_link_is_blocked_and_rolled_back(self):
        for git_mv in (False, True):
            with self.subTest(git_mv=git_mv):
                self.tearDown()
                self.setUp()
                src, old, new = self._rename(git_mv)
                self._append(src, "\n[[old-concept]]\n")
                rc, out = self.gated(*self.RENAME, "--rollback")
                self.assertEqual(rc, 4)
                self.assertIn("-> old-concept. Fix: repoint the link: this ingest removes pages/concepts/old-concept.md", out)
                self.assertTrue(old.is_file())
                self.assertFalse(new.exists())
                self.assertEqual(git(self.root, "status", "--porcelain", "--", "wiki/pages"), "")
                saved = Path(re.search(r"Copies of the 2 listed pages: (.+)", out).group(1).strip())
                self.addCleanup(shutil.rmtree, saved, True)
                self.assertIn("Renamed.", (saved / "pages/concepts/new-concept.md").read_text(encoding="utf-8"))

    def test_unlisted_deletion_stays_out(self):
        self._page("concepts", "user-page", "User")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "user page")
        (self.wiki / "pages" / "concepts" / "user-page.md").unlink()  # the user's own deletion
        self._linked_pair()
        self.assertEqual(self.gated(*self.PAIR)[0], 0)
        self.assertNotIn("user-page.md", git(self.root, "show", "--name-only", "--format=", "HEAD"))

    def test_hints_resolve_the_link_shapes_seen_in_past_ingests(self):
        disk = {"ido-levi": {"path": "pages/entities/ido-levi.md"}, "context7": {"path": "pages/entities/context7.md"}}
        for target, want in [("Ido Levi", "write [[ido-levi|Ido Levi]]"), ("context7.md", "write [[context7]]"),
                             ("pages/entities/context7", "write [[context7]]"), ("context7\\", "write [[context7]]")]:
            self.assertEqual(ingest_commit.fix_hint("broken_links", ("p", target), [], disk), want)

    def test_derives_lists_and_commits_only_listed_paths(self):
        self._page("sources", "2026-11-16-src", "Src")
        old = self.wiki / "pages" / "concepts" / "old-concept.md"
        old.write_text(old.read_text(encoding="utf-8") + "\nMore.\n", encoding="utf-8")
        (self.root / "unrelated.txt").write_text("b\n", encoding="utf-8")
        git(self.root, "add", "unrelated.txt")  # the user's own staged change
        rc = self.run_commit("--paths", "pages/sources/2026-11-16-src.md", "pages/concepts/old-concept.md",
                             "--trailer", "Co-Authored-By: Bot <b@example.com>")
        self.assertEqual(rc, 0)
        files = git(self.root, "show", "--name-status", "--format=", "HEAD").split("\n")
        self.assertIn("A\twiki/pages/sources/2026-11-16-src.md", files)
        self.assertIn("M\twiki/pages/concepts/old-concept.md", files)
        self.assertFalse(any("unrelated.txt" in f for f in files))
        self.assertIn("unrelated.txt", git(self.root, "diff", "--cached", "--name-only"))  # still staged
        msg = git(self.root, "log", "-1", "--format=%B")
        self.assertTrue(msg.startswith("ingest: Test Source"))
        self.assertIn("- Created: 2026-11-16-src", msg)
        self.assertIn("- Updated: old-concept", msg)
        self.assertIn("Co-Authored-By: Bot <b@example.com>", msg)
        head = git(self.root, "rev-parse", "--short", "HEAD").strip()
        log = (self.wiki / "log.md").read_text(encoding="utf-8")
        self.assertIn("ingest | Test Source", log)
        self.assertIn(f"- Commit: {head}", log)
        self.assertIn("- Created: 2026-11-16-src", log)
        # index outputs were generated and committed alongside
        self.assertTrue(any("wiki/pages/indexes/" in f for f in files))

    def test_comma_list_and_wiki_prefix_accepted(self):
        self._page("concepts", "new-a", "A")
        self._page("concepts", "new-b", "B")
        rc = self.run_commit("--paths", "wiki/pages/concepts/new-a.md,pages/concepts/new-b.md")
        self.assertEqual(rc, 0)
        self.assertIn("- Created: new-a, new-b", git(self.root, "log", "-1", "--format=%B"))

    def test_bad_path_commits_nothing(self):
        before = git(self.root, "rev-parse", "HEAD")
        self.assertEqual(self.run_commit("--paths", "pages/concepts/missing.md"), 1)
        self.assertEqual(self.run_commit("--paths", "log.md"), 1)
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), before)

    def test_unchanged_pages_commit_nothing(self):
        # commit the index outputs first, so a regen produces no diff
        ingest_commit.script("update_index.py", str(self.wiki))
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "index")
        before = git(self.root, "rev-parse", "HEAD")
        self.assertEqual(self.run_commit("--paths", "pages/concepts/old-concept.md"), 1)
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), before)

    def test_bad_decision_value_rejected(self):
        self._page("concepts", "new-a", "A")
        self.assertEqual(self.run_commit("--paths", "pages/concepts/new-a.md", "--verify-decision", "new-a=X"), 1)


if __name__ == "__main__":
    unittest.main()
