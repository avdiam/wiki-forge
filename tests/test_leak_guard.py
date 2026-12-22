"""Leak guard: shipped plugin files must not carry one user's data.

The plugin grew out of a private wiki, so examples and comments can pick up
strings that belong to that wiki. This scans everything the plugin ships
(skills, agents, scripts, hooks, profiles, templates, docs, manifests; not the
tests) for five kinds of string:

  - home-directory paths (`C:\\Users\\<name>`, `/home/<name>`, `/Users/<name>`);
  - the maintainer's GitHub user anywhere except the plugin's own repo name;
  - email addresses outside the reserved example domains;
  - slugs of the source wiki's hub pages, which mean nothing in another wiki;
  - surnames of authors that wiki cites most.

Product names and people the plugin credits (`claude-code`, Karpathy) are not
listed: they are legitimate in the ai-tech profile and in the docs.

Run:  python run_tests.py   (from the tests dir; or run this file directly)
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

SCANNED = ["skills", "agents", "scripts", "hooks", "profiles", ".claude-plugin",
           ".github", "README.md", "CHANGELOG.md", "llms.txt", "requirements.txt"]
TEXT_SUFFIXES = {".md", ".py", ".json", ".txt", ".yml", ".yaml", ".sh", ".html", ".css", ".js", ".toml"}

REPO = "avdiam/wiki-forge"
HUB_SLUGS = [
    "agent-harness", "agent-memory-systems", "agent-skills-standard", "alireza-rezvani",
    "chew-loong-nian", "claude-code-agent-teams", "claude-code-hooks", "claude-code-plugins",
    "claude-code-skills", "claude-code-subagents", "configuration-paradox", "context-compaction",
    "first-hand-llm-wiki-build-reports", "generator-evaluator-pattern", "jaroslaw-wasowski",
    "joe-njenga", "llm-wiki-failure-modes", "llm-wiki-pattern", "marco-kotrotsos",
    "multi-agent-coordination-infrastructure", "rick-hightower", "skill-authoring-best-practices",
]

# Surnames of the source wiki's most-cited authors, for mentions in prose.
SOURCE_AUTHORS = ["hightower", "karhade", "kotrotsos", "njenga", "wasowski"]

PATTERNS = {
    "home path": re.compile(
        r"(?:\b[A-Za-z]:[\\/]+Users[\\/]+|(?<![\w.~}-])/(?:home|Users)/)(?![<{$%*])[\w.-]+", re.I),
    "GitHub user": re.compile(
        r"\b" + REPO.split("/")[0] + r"\b(?!/" + REPO.split("/")[1] + r"\b)", re.I),
    "email": re.compile(
        r"\b[\w.+-]+@(?!(?:[\w-]+\.)*example\.(?:com|org|net)\b)[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b"),
    "source author": re.compile(r"\b(?:" + "|".join(SOURCE_AUTHORS) + r")\b", re.I),
    "hub slug": re.compile(r"(?<![\w-])(?:" + "|".join(HUB_SLUGS) + r")(?![\w-])"),
}


def find_leaks(text: str) -> list[tuple[int, str, str]]:
    """Return (line number, kind, matched text) for every leak in `text`."""
    return [(n, kind, m.group(0))
            for n, line in enumerate(text.splitlines(), 1)
            for kind, pattern in PATTERNS.items()
            for m in pattern.finditer(line)]


def _forge_root() -> Path:
    here = Path(__file__).resolve()
    for cand in (here.parents[2] / "wiki-forge", here.parents[1]):
        if (cand / ".claude-plugin" / "plugin.json").is_file():
            return cand
    raise RuntimeError(f"cannot locate the plugin root from {here}")


def _shipped_files(root: Path) -> list[Path]:
    files = []
    for name in SCANNED:
        path = root / name
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            files += [f for f in sorted(path.rglob("*"))
                      if f.is_file() and f.suffix in TEXT_SUFFIXES and "__pycache__" not in f.parts]
    return files


class FindLeaksTests(unittest.TestCase):
    def _kinds(self, text: str) -> list[str]:
        return [kind for _, kind, _ in find_leaks(text)]

    def test_home_paths(self):
        for text in (r"C:\Users\jane\wiki", "C:/Users/jane/wiki", r'"C:\\Users\\jane"',
                     "/home/jane/wiki", "/Users/jane/wiki"):
            self.assertEqual(self._kinds(text), ["home path"], text)

    def test_placeholder_paths_allowed(self):
        for text in (r"C:\Users\<name>\wiki", "/home/<name>/wiki", "~/wiki", "$HOME/wiki",
                     "https://example.com/home/page"):
            self.assertEqual(self._kinds(text), [], text)

    def test_github_user(self):
        self.assertEqual(self._kinds("github.com/avdiam/wiki-forge"), [])
        self.assertEqual(self._kinds("github.com/avdiam/other"), ["GitHub user"])
        self.assertEqual(self._kinds("by avdiam"), ["GitHub user"])

    def test_email(self):
        self.assertEqual(self._kinds("you@example.com"), [])
        self.assertEqual(self._kinds("jane.doe@mail.org"), ["email"])

    def test_hub_slug_whole_word_only(self):
        self.assertEqual(self._kinds("see [[agent-harness]]"), ["hub slug"])
        self.assertEqual(self._kinds("Hightower argues"), ["source author"])
        self.assertEqual(self._kinds("my-agent-harness-notes"), [])


class ShippedFilesTests(unittest.TestCase):
    """The actual guard: run the scan over the shipped tree."""

    def test_shipped_files_clean(self):
        root = _forge_root()
        files = _shipped_files(root)
        self.assertGreater(len(files), 50, "scan found too few files; is SCANNED stale?")
        leaks = [f"{f.relative_to(root).as_posix()}:{n}: {kind}: {hit}"
                 for f in files
                 for n, kind, hit in find_leaks(f.read_text(encoding="utf-8"))]
        self.assertEqual(leaks, [], "personal or source-wiki strings in shipped files:\n" + "\n".join(leaks))


if __name__ == "__main__":
    unittest.main(verbosity=2)
