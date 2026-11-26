"""Tests for `query_template_signals.py` — /wiki-query gaps + debate briefs ([Query templates], s148).

Pins: inbound counts one per distinct linking page with no self-links; gaps
ranks thin non-source pages by inbound and skips unlinked and source pages,
lists empty/near-empty authoritative categories, and keeps only weak
query/summarize rows (graph/ask rows and strong scores are dropped); debate
puts callout-bearing pairs first, ignores prose that merely names the callout,
and scopes by --slugs; --slugs with gaps is rejected.

Run:  python run_tests.py   (from the tests dir; or run this file directly)
"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path


def _scripts_dir() -> Path:
    here = Path(__file__).resolve()
    for cand in (here.parents[2] / "wiki-forge" / "scripts", here.parents[1] / "scripts"):
        if cand.is_dir():
            return cand
    raise RuntimeError(f"cannot locate helper-scripts dir from {here}")


sys.path.insert(0, str(_scripts_dir()))
import query_template_signals as qts  # noqa: E402

CATEGORIES = """# Categories

## Authoritative category list

- `agents` — agent things
- `memory` — memory things
- `empty-cat` — nothing here yet

## Other
"""


def _page(title, ptype, category, sources, body, extra=""):
    src = "".join(f'\n  - "{s}"' for s in sources) if sources else " []"
    return (f'---\ntitle: "{title}"\ntype: {ptype}\ncategory: {category}\n'
            f"confidence: 0.8\nsources:{src}\n{extra}---\n\n{body}\n")


PAGES = {
    "concepts/hub": _page("Hub", "concept", "agents", ["a.md"], "Thin hub. [[hub]]"),
    "concepts/solid": _page("Solid", "concept", "agents", ["a.md", "b.md"], "[[hub]] [[hub]] [[lonely]]"),
    "concepts/lonely": _page("Lonely", "concept", "memory", ["a.md"], "Nobody links here? [[hub]]"),
    "concepts/unlinked": _page("Unlinked", "concept", "agents", ["a.md"], "[[hub]]"),
    "entities/alpha": _page("Alpha", "entity", "agents", ["a.md", "b.md"],
                            "> [!WARNING] Contradiction Detected: alpha says X, beta says Y.\n[[hub]] [[beta]]",
                            'contradicts:\n  - "[[beta]]"\n'),
    "entities/beta": _page("Beta", "entity", "agents", ["a.md", "b.md"], "[[alpha]] [[hub]]",
                           'contradicts:\n  - "[[alpha]]"\n'),
    "entities/gamma": _page("Gamma", "entity", "agents", ["a.md", "b.md"],
                            "[[delta]] [[solid]]", 'contradicts:\n  - "[[delta]]"\n'),
    "entities/delta": _page("Delta", "entity", "agents", ["a.md", "b.md"],
                            "[[gamma]] [[solid]]", 'contradicts:\n  - "[[gamma]]"\n'),
    "concepts/meta": _page("Meta", "concept", "agents", ["a.md", "b.md"],
                           "Every conflict gets a `> [!WARNING] Contradiction Detected:` callout. [[hub]]"),
    "sources/src-one": _page("Src", "source", "agents", ["a.md"], "[[hub]]"),
}
# "src-one" is linked from nowhere but is a source page; "unlinked" has no inbound.

QUERY_LOG = [
    {"query_skill": "query", "query": "weak one", "top_score": 0.31, "timestamp": "2026-05-01T00:00:00"},
    {"query_skill": None, "query": "x" * 400, "top_score": 0.2, "timestamp": "2026-05-02T00:00:00"},
    {"query_skill": "summarize", "query": "strong", "top_score": 0.9, "timestamp": "2026-05-03T00:00:00"},
    {"query_skill": "graph", "query": "neighbors hub", "top_score": 0.1, "timestamp": "2026-05-04T00:00:00"},
    {"query_skill": "ask", "query": "routed", "top_score": None, "timestamp": "2026-05-05T00:00:00"},
]


class QueryTemplateSignalsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wiki = Path(self.tmp.name) / "wiki"
        for rel, text in PAGES.items():
            p = self.wiki / "pages" / f"{rel}.md"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        (self.wiki / "CATEGORIES.md").write_text(CATEGORIES, encoding="utf-8")
        (self.wiki / ".meta").mkdir()
        (self.wiki / ".meta" / "query_log.jsonl").write_text(
            "\n".join(json.dumps(r) for r in QUERY_LOG) + "\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = qts.main([str(self.wiki), *args])
        return code, (json.loads(out.getvalue()) if out.getvalue() else None), err.getvalue()

    def test_inbound_distinct_pages_no_self(self):
        inbound = qts.inbound_counts(qts.collect_pages(self.wiki))
        # hub: linked by solid (twice, counts once), lonely, unlinked, alpha, beta, meta, src-one; self-link ignored
        self.assertEqual(inbound["hub"], 7)
        self.assertEqual(inbound["unlinked"], 0)

    def test_gaps_ranks_thin_by_inbound(self):
        code, out, _ = self.run_cli("gaps")
        self.assertEqual(code, 0)
        slugs = [r["slug"] for r in out["load_bearing_thin"]]
        self.assertEqual(slugs, ["hub", "lonely"])          # unlinked (0 inbound) and src-one (source) skipped
        self.assertEqual(out["load_bearing_thin"][0]["why_thin"], ["1 source"])

    def test_gaps_thin_categories(self):
        _, out, _ = self.run_cli("gaps")
        cats = {r["category"]: r["pages"] for r in out["thin_categories"]}
        self.assertEqual(cats, {"empty-cat": 0, "memory": 1})
        self.assertEqual(out["thin_categories"][0]["category"], "empty-cat")

    def test_gaps_weak_queries(self):
        _, out, _ = self.run_cli("gaps")
        weak = out["weak_queries"]
        self.assertEqual([w["top_score"] for w in weak], [0.2, 0.31])
        self.assertEqual(len(weak[0]["query"]), qts.QUERY_CHARS)
        self.assertEqual(weak[1]["date"], "2026-05-01")

    def test_debate_callout_pairs_first_and_prose_mentions_ignored(self):
        code, out, _ = self.run_cli("debate")
        self.assertEqual(code, 0)
        self.assertEqual(out["typed_pairs_total"], 2)
        self.assertEqual(out["typed_pairs"][0]["pair"], ["alpha", "beta"])
        self.assertIsNotNone(out["typed_pairs"][0]["callout"])
        self.assertIsNone(out["typed_pairs"][1]["callout"])
        self.assertEqual([c["slug"] for c in out["callout_pages"]], ["alpha"])   # meta's inline mention dropped

    def test_debate_scoped_by_slugs(self):
        _, out, _ = self.run_cli("debate", "--slugs", "gamma, solid")
        self.assertEqual([p["pair"] for p in out["typed_pairs"]], [["delta", "gamma"]])
        self.assertEqual(out["callout_pages"], [])
        self.assertEqual(out["scope"], "2 slugs")

    def test_slugs_rejected_for_gaps(self):
        code, out, err = self.run_cli("gaps", "--slugs", "hub")
        self.assertEqual(code, 1)
        self.assertIn("debate only", err)


if __name__ == "__main__":
    unittest.main()
