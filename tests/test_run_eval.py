"""Tests for `run_eval.py` — the retrieval-quality eval harness ([Eval harness], s151).

Pins: benchmark parsing (comments skipped, malformed rows rejected with the
line number, duplicate ids rejected); per-question scoring (recall@K, hit@K,
reciprocal rank; a label whose page is gone is STALE and never a miss; an
all-stale question is skipped); the rolling-median regression check only
compares runs on the same benchmark content, search mode, K and variation
setting; end-to-end with a fake search: a hybrid run appends one log row, a
BM25 fallback exits 2 and logs nothing, `--only` never logs.

Run:  python run_tests.py   (from the tests dir; or run this file directly)
"""

import io
import json
import sys
import tempfile
import types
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
import run_eval  # noqa: E402


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class LoadBenchmarkTests(unittest.TestCase):
    def test_comments_and_blanks_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            p = _write(Path(d) / "b.jsonl", '// header\n\n{"id": "q1", "query": "x", "expected": ["a"]}\n')
            rows, errors = run_eval.load_benchmark(p)
        self.assertEqual(errors, [])
        self.assertEqual([r["id"] for r in rows], ["q1"])

    def test_malformed_rows_reported_with_line(self):
        text = "\n".join([
            '{"id": "q1", "query": "x", "expected": ["a"]}',
            "not json",
            '{"id": "q2", "query": "y", "expected": []}',
            '{"id": "q1", "query": "z", "expected": ["b"]}',
            '{"query": "no id", "expected": ["c"]}',
        ])
        with tempfile.TemporaryDirectory() as d:
            rows, errors = run_eval.load_benchmark(_write(Path(d) / "b.jsonl", text))
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(errors), 4)
        self.assertTrue(errors[0].startswith("line 2"))
        self.assertIn("duplicate id q1", errors[2])


class ScoreQuestionTests(unittest.TestCase):
    EXISTING = {"a", "b", "c", "d"}

    def test_partial_recall_and_rr(self):
        q = run_eval.score_question(["a", "b"], ["x", "a", "y", "z", "w", "v", "b"], self.EXISTING, 5)
        self.assertEqual(q["ranks"], {"a": 2, "b": 7})
        self.assertEqual(q["recall_k"], 0.5)
        self.assertEqual(q["recall_10"], 1.0)
        self.assertEqual(q["hit_k"], 1.0)
        self.assertEqual(q["rr"], 0.5)

    def test_not_found_is_miss(self):
        q = run_eval.score_question(["c"], ["x", "y"], self.EXISTING, 5)
        self.assertEqual(q["ranks"], {"c": None})
        self.assertEqual((q["recall_k"], q["hit_k"], q["rr"]), (0.0, 0.0, 0.0))

    def test_stale_label_excluded_not_missed(self):
        q = run_eval.score_question(["a", "gone"], ["a"], self.EXISTING, 5)
        self.assertEqual(q["stale"], ["gone"])
        self.assertEqual(q["recall_k"], 1.0)

    def test_all_stale_unscored(self):
        q = run_eval.score_question(["gone"], ["a"], self.EXISTING, 5)
        self.assertFalse(q["scored"])

    def test_aggregate(self):
        qs = [
            run_eval.score_question(["a"], ["a"], self.EXISTING, 5),
            run_eval.score_question(["b"], ["x"], self.EXISTING, 5),
            run_eval.score_question(["gone"], [], self.EXISTING, 5),
        ]
        m = run_eval.aggregate(qs)
        self.assertEqual(m["recall_at_k"], 50.0)
        self.assertEqual(m["mrr"], 0.5)
        self.assertIsNone(run_eval.aggregate([qs[2]])["recall_at_k"])


class RegressionCheckTests(unittest.TestCase):
    def _row(self, r, sha="s1", mode="hybrid", k=5, var=True):
        return {"benchmark_sha": sha, "search_mode": mode, "top_k": k, "variations": var, "recall_at_k": r}

    def test_no_baseline(self):
        reg = run_eval.regression_check([], "s1", "hybrid", 5, 80.0)
        self.assertEqual((reg["median"], reg["flag"]), (None, False))

    def test_drop_of_ten_flags(self):
        prior = [self._row(80.0), self._row(82.0), self._row(78.0)]
        reg = run_eval.regression_check(prior, "s1", "hybrid", 5, 70.0)
        self.assertEqual(reg["median"], 80.0)
        self.assertTrue(reg["flag"])
        self.assertFalse(run_eval.regression_check(prior, "s1", "hybrid", 5, 70.1)["flag"])

    def test_incomparable_rows_ignored(self):
        prior = [self._row(99.0, sha="old"), self._row(99.0, mode="bm25_only"),
                 self._row(99.0, k=10), self._row(99.0, var=False), self._row(60.0)]
        reg = run_eval.regression_check(prior, "s1", "hybrid", 5, 55.0)
        self.assertEqual((reg["baseline_runs"], reg["median"], reg["flag"]), (1, 60.0, False))

    def test_other_search_code_ignored(self):
        prior = [dict(self._row(90.0), search_sha="old"), dict(self._row(60.0), search_sha="new")]
        reg = run_eval.regression_check(prior, "s1", "hybrid", 5, 60.0, "new")
        self.assertEqual((reg["baseline_runs"], reg["median"]), (1, 60.0))

    def test_search_sha_is_stable(self):
        self.assertEqual(run_eval.search_sha(), run_eval.search_sha())
        self.assertNotEqual(run_eval.search_sha(), "unknown")

    def test_window_is_last_five(self):
        prior = [self._row(10.0)] * 3 + [self._row(90.0)] * 5
        self.assertEqual(run_eval.regression_check(prior, "s1", "hybrid", 5, 90.0)["median"], 90.0)


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wiki = Path(self.tmp.name) / "wiki"
        for slug in ("alpha", "beta"):
            _write(self.wiki / "pages" / "concepts" / f"{slug}.md", "---\ntitle: x\n---\n")
        _write(self.wiki / ".eval" / "benchmark.jsonl", "\n".join([
            '{"id": "q1", "query": "alpha", "variations": ["a2"], "expected": ["alpha"]}',
            '{"id": "q2", "query": "beta", "expected": ["beta", "renamed"]}',
        ]))
        self.mode = "hybrid"
        self.calls = []
        fake = types.ModuleType("hybrid_search")

        def search(wiki_root, queries, top_k=5):
            self.calls.append(queries)
            q = queries[0] if isinstance(queries, list) else queries
            ranked = ["alpha", "beta"] if q == "alpha" else ["x"] * 6 + ["beta"]
            return {"search_mode": self.mode, "dense_backend": "bruteforce", "corpus_size": 2,
                    "results": [{"slug": s, "score": 0.9} for s in ranked]}

        fake.search = search
        self._saved = sys.modules.get("hybrid_search")
        sys.modules["hybrid_search"] = fake

    def tearDown(self):
        if self._saved is not None:
            sys.modules["hybrid_search"] = self._saved
        else:
            sys.modules.pop("hybrid_search", None)
        self.tmp.cleanup()

    def _run(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = run_eval.main([str(self.wiki), *extra])
        return code, out.getvalue(), err.getvalue()

    def _log(self):
        p = self.wiki / ".meta" / "eval_log.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def test_hybrid_run_logs_one_row(self):
        code, out, _ = self._run()
        self.assertEqual(code, 0)
        self.assertIn("q2", out)
        self.assertIn("q2:renamed", out)
        rows = self._log()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["recall_at_k"], 50.0)
        self.assertEqual(row["misses"], ["q2"])
        self.assertEqual(row["stale_labels"], ["q2:renamed"])
        self.assertEqual(self.calls[0], ["alpha", "a2"])
        self.assertEqual(self.calls[1], "beta")

    def test_second_run_compares_to_first(self):
        self._run()
        code, out, _ = self._run("--json")
        self.assertEqual(json.loads(out)["regression"]["baseline_runs"], 1)

    def test_bm25_fallback_refused(self):
        self.mode = "bm25_only"
        code, _, err = self._run()
        self.assertEqual(code, 2)
        self.assertIn("PYTHONPATH", err)
        self.assertEqual(self._log(), [])
        code, _, _ = self._run("--allow-bm25")
        self.assertEqual(code, 0)
        self.assertEqual(self._log()[0]["search_mode"], "bm25_only")

    def test_only_never_logs(self):
        code, out, _ = self._run("--only", "q1")
        self.assertEqual(code, 0)
        self.assertEqual(self._log(), [])
        self.assertNotIn("q2", out)

    def test_no_variations_sends_original_only(self):
        self._run("--no-variations", "--no-log")
        self.assertEqual(self.calls[0], "alpha")

    def test_missing_benchmark_exits_1(self):
        (self.wiki / ".eval" / "benchmark.jsonl").unlink()
        code, _, err = self._run()
        self.assertEqual(code, 1)
        self.assertIn("benchmark not found", err)


if __name__ == "__main__":
    unittest.main()
