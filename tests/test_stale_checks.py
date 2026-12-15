"""Tests for lint_wiki.py's staleness checks (s160, stale-check noise).

- check_stale: age alone never flags; a non-source page flags when a source
  ingested after its last_updated links to it (past the grace window), or on
  `stale: true`. Source pages only flag on `stale: true`.
- ingest_dates: parses log.md `- Created:` lines in every written form.
- check_stale_source: flags only pollable (URL, not paywalled) old sources
  with no real poll in the window; keeps the malformed-captured flags.

Run:  python run_tests.py   (from the tests dir; or run this file directly)
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

here = Path(__file__).resolve()


def _scripts_dir() -> Path:
    for cand in (
        here.parents[2] / "wiki-forge" / "scripts",
        here.parents[1] / "scripts",
    ):
        if cand.is_dir():
            return cand
    raise RuntimeError(f"cannot locate helper-scripts dir from {here}")


sys.path.insert(0, str(_scripts_dir()))

import lint_wiki as lw  # noqa: E402


def _ago(days: int) -> str:
    return (date.today() - timedelta(days=days)).isoformat()


def _page(ptype: str, fm: dict, body: str = "") -> dict:
    return {"path": f"pages/{ptype}/x.md", "type": ptype, "frontmatter": fm, "body": body}


class TestCheckStale(unittest.TestCase):
    def test_age_alone_never_flags(self):
        pages = {"old": _page("concepts", {"last_updated": _ago(400)}),
                 "src": _page("sources", {"captured": _ago(500), "last_updated": _ago(500)})}
        self.assertEqual(lw.check_stale(pages), [])

    def test_newer_linking_source_flags(self):
        pages = {"old": _page("concepts", {"last_updated": _ago(200)}),
                 "s1": _page("sources", {"captured": _ago(100)}, "See [[old|the page]] and [[old#x]].")}
        issues = lw.check_stale(pages)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["newer_sources"], ["s1"])
        self.assertIn("1 newer source(s)", issues[0]["reason"])

    def test_older_linking_source_does_not_flag(self):
        pages = {"old": _page("concepts", {"last_updated": _ago(200)}),
                 "s1": _page("sources", {"captured": _ago(300)}, "[[old]]")}
        self.assertEqual(lw.check_stale(pages), [])

    def test_grace_window(self):
        pages = {"recent": _page("entities", {"last_updated": _ago(40)}),
                 "s1": _page("sources", {"captured": _ago(10)}, "[[recent]]")}
        self.assertEqual(lw.check_stale(pages), [])
        self.assertEqual(len(lw.check_stale(pages, 30)), 1)

    def test_ingest_date_beats_captured_and_last_updated(self):
        # Captured before the page's edit, but ingested after it: flags.
        pages = {"old": _page("concepts", {"last_updated": _ago(200)}),
                 "s1": _page("sources", {"captured": _ago(300), "last_updated": _ago(300)}, "[[old]]")}
        self.assertEqual(lw.check_stale(pages), [])
        ingested = {"s1": date.today() - timedelta(days=150)}
        self.assertEqual(len(lw.check_stale(pages, ingested=ingested)), 1)
        # A touch-up bumping the source's last_updated is not newness.
        pages["s1"]["frontmatter"]["last_updated"] = _ago(5)
        self.assertEqual(lw.check_stale(pages), [])

    def test_source_pages_only_flag_explicit(self):
        pages = {"s0": _page("sources", {"captured": _ago(300), "last_updated": _ago(300)}),
                 "s1": _page("sources", {"captured": _ago(10)}, "[[s0]]")}
        self.assertEqual(lw.check_stale(pages), [])
        pages["s0"]["frontmatter"]["stale"] = True
        self.assertEqual([i["reason"] for i in lw.check_stale(pages)], ["stale: true in frontmatter"])


class TestIngestDates(unittest.TestCase):
    def test_parses_all_created_forms(self):
        log = (
            "# Log\n\n"
            "## [2026-04-15 14:30] ingest | A\n"
            "- Created: pages/sources/2026-04-15-a.md, pages/concepts/c.md\n\n"
            "## [2026-04-20 10:00] ingest | B\n"
            "- Created: sources/2026-04-19-b, entities/e\n"
            "- Updated: c\n\n"
            "## [2026-04-21 10:00] lint | full\n"
            "- Created: not-an-ingest\n\n"
            "## [2026-04-22 10:00] ingest | C\n"
            "- Created: 2026-04-21-c, c\n"
        )
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "log.md").write_text(log, encoding="utf-8")
            got = lw.ingest_dates(Path(t))
        self.assertEqual(got["2026-04-15-a"], date(2026, 4, 15))
        self.assertEqual(got["2026-04-19-b"], date(2026, 4, 20))
        self.assertEqual(got["2026-04-21-c"], date(2026, 4, 22))
        self.assertEqual(got["c"], date(2026, 4, 15))  # first creation wins
        self.assertNotIn("not-an-ingest", got)

    def test_missing_log(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(lw.ingest_dates(Path(t)), {})


class TestCheckStaleSource(unittest.TestCase):
    def _setup(self, t: str, urls: dict[str, str | None], polls: list[dict] | None = None):
        root = Path(t)
        wiki = root / "wiki"
        (wiki / ".meta").mkdir(parents=True)
        (root / "vault").mkdir()
        pages = {}
        for slug, url in urls.items():
            fm = f"---\nurl: {url}\n---\n" if url else "---\ntitle: x\n---\n"
            (root / "vault" / f"{slug}.md").write_text(fm + "body\n", encoding="utf-8")
            pages[slug] = {"path": f"pages/sources/{slug}.md", "type": "sources",
                           "frontmatter": {"captured": _ago(300), "sources": [f"vault/{slug}.md"]},
                           "body": ""}
        if polls:
            (wiki / ".meta" / "source_freshness.jsonl").write_text(
                "".join(json.dumps(r) + "\n" for r in polls), encoding="utf-8")
        return wiki, pages

    def test_only_pollable_flag(self):
        with tempfile.TemporaryDirectory() as t:
            wiki, pages = self._setup(t, {"open": "https://example.org/a",
                                          "paywall": "https://medium.com/@x/a",
                                          "nourl": None})
            issues = lw.check_stale_source(pages, wiki)
        self.assertEqual([i["page"] for i in issues], ["pages/sources/open.md"])
        self.assertIn("never polled", issues[0]["reason"])

    def test_recent_real_poll_clears_old_or_skipped_does_not(self):
        polled_recent = (date.today() - timedelta(days=20)).isoformat() + "T10:00:00"
        polled_old = (date.today() - timedelta(days=250)).isoformat() + "T10:00:00"
        polls = [{"slug": "a", "polled_at": polled_recent, "http_status": 200},
                 {"slug": "b", "polled_at": polled_old, "http_status": 200},
                 {"slug": "c", "polled_at": polled_recent, "http_status": "error"}]
        with tempfile.TemporaryDirectory() as t:
            wiki, pages = self._setup(t, {s: f"https://example.org/{s}" for s in "abc"}, polls)
            flagged = {Path(i["page"]).stem: i["reason"] for i in lw.check_stale_source(pages, wiki)}
        self.assertEqual(sorted(flagged), ["b", "c"])
        self.assertIn("last polled", flagged["b"])
        self.assertIn("never polled", flagged["c"])

    def test_young_and_malformed(self):
        with tempfile.TemporaryDirectory() as t:
            wiki, pages = self._setup(t, {"young": "https://example.org/y"})
            pages["young"]["frontmatter"]["captured"] = _ago(10)
            pages["nocap"] = {"path": "pages/sources/nocap.md", "type": "sources",
                              "frontmatter": {}, "body": ""}
            pages["badcap"] = {"path": "pages/sources/badcap.md", "type": "sources",
                               "frontmatter": {"captured": "May 2026"}, "body": ""}
            reasons = {Path(i["page"]).stem: i["reason"] for i in lw.check_stale_source(pages, wiki)}
        self.assertEqual(reasons, {"nocap": "captured: missing",
                                   "badcap": "captured: 'May 2026' unparseable"})

    def test_days_from_argument(self):
        with tempfile.TemporaryDirectory() as t:
            wiki, pages = self._setup(t, {"a": "https://example.org/a"})
            self.assertEqual(len(lw.check_stale_source(pages, wiki, 180)), 1)
            self.assertEqual(lw.check_stale_source(pages, wiki, 400), [])


if __name__ == "__main__":
    unittest.main()
