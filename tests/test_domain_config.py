"""Unit tests for `domain_config.py` — the per-wiki domain profile (Domain-config
slice 1, s152): base-profile resolution, add/remove layering, the CLI, and the
consumers that read it (extract_page_metadata loaders, list_verify_flags'
person category, lint_wiki's staleness thresholds).

Run:  python run_tests.py   (from the tests dir; or run this file directly)
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

import domain_config as dc  # noqa: E402  (run_tests.py puts the scripts dir on sys.path)
import extract_page_metadata as epm  # noqa: E402
import lint_wiki  # noqa: E402
import list_verify_flags as lvf  # noqa: E402


def _wiki(tmp: str, config: dict | None = None) -> Path:
    wiki = Path(tmp) / "wiki"
    (wiki / ".meta").mkdir(parents=True)
    (wiki / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
    if config is not None:
        (wiki / ".meta" / "domain-config.json").write_text(json.dumps(config), encoding="utf-8")
    return wiki


def _cli(argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = dc.main(argv)
    return rc, json.loads(buf.getvalue())


class TestShippedProfiles(unittest.TestCase):
    def test_both_profiles_ship_every_list_key(self):
        self.assertIn("generic", dc.shipped_profiles())
        self.assertIn("ai-tech", dc.shipped_profiles())
        for name in ("generic", "ai-tech"):
            prof = dc.load_profile(name)
            self.assertEqual(prof["profile"], name)
            self.assertTrue(prof["person_category"])
            for k in dc.LIST_KEYS:
                self.assertIsInstance(prof[k], list, f"{name}.{k}")

    def test_generic_is_domain_neutral(self):
        tier1 = dc.load_profile("generic")["credibility_tier_1"]
        self.assertIn("*.edu", tier1)
        self.assertNotIn("anthropic.com", tier1)

    def test_unknown_base_raises(self):
        with self.assertRaises(dc.DomainConfigError):
            dc.load_profile("no-such-domain")


class TestResolve(unittest.TestCase):
    def test_unconfigured_wiki_resolves_generic(self):
        with tempfile.TemporaryDirectory() as t:
            r = dc.resolve(_wiki(t), discover=False)
            self.assertEqual(r["base"], "generic")
            self.assertFalse(r["configured"])
            self.assertEqual(r["person_category"], "people")

    def test_no_wiki_resolves_generic(self):
        r = dc.resolve(None, discover=False)
        self.assertEqual(r["base"], "generic")
        self.assertIsNone(r["config_path"])

    def test_add_and_remove_layers(self):
        cfg = {"base": "ai-tech",
               "classifier": {"add": {"credibility_tier_1": ["new.example", "anthropic.com"]},
                              "remove": {"credibility_tier_1": ["arxiv.org"]}}}
        with tempfile.TemporaryDirectory() as t:
            r = dc.resolve(_wiki(t, cfg), discover=False)
            t1 = r["credibility_tier_1"]
            self.assertIn("new.example", t1)
            self.assertNotIn("arxiv.org", t1)
            self.assertEqual(t1.count("anthropic.com"), 1)  # dedup
            self.assertEqual(r["person_category"], "ai-practitioners")

    def test_person_category_override(self):
        with tempfile.TemporaryDirectory() as t:
            r = dc.resolve(_wiki(t, {"base": "generic", "person_category": "chefs"}), discover=False)
            self.assertEqual(r["person_category"], "chefs")

    def test_unknown_classifier_key_raises(self):
        with tempfile.TemporaryDirectory() as t:
            w = _wiki(t, {"base": "generic", "classifier": {"add": {"tier_9": ["x"]}}})
            with self.assertRaises(dc.DomainConfigError):
                dc.resolve(w, discover=False)

    def test_malformed_json_raises(self):
        with tempfile.TemporaryDirectory() as t:
            w = _wiki(t)
            (w / ".meta" / "domain-config.json").write_text("{nope", encoding="utf-8")
            with self.assertRaises(dc.DomainConfigError):
                dc.resolve(w, discover=False)

    def test_discovery_via_env(self):
        with tempfile.TemporaryDirectory() as t:
            w = _wiki(t, {"base": "ai-tech"})
            old = os.environ.get("WIKI_FORGE_WIKI")
            os.environ["WIKI_FORGE_WIKI"] = str(w)
            try:
                self.assertEqual(dc.resolve()["base"], "ai-tech")
            finally:
                if old is None:
                    del os.environ["WIKI_FORGE_WIKI"]
                else:
                    os.environ["WIKI_FORGE_WIKI"] = old


class TestCli(unittest.TestCase):
    def test_init_refuses_overwrite_without_force(self):
        with tempfile.TemporaryDirectory() as t:
            w = _wiki(t)
            rc, out = _cli(["init", "--wiki", str(w), "--base", "ai-tech"])
            self.assertEqual(rc, 0)
            self.assertEqual(out["config"]["base"], "ai-tech")
            rc, out = _cli(["init", "--wiki", str(w), "--base", "generic"])
            self.assertEqual(rc, 2)
            rc, _ = _cli(["init", "--wiki", str(w), "--base", "generic", "--force"])
            self.assertEqual(rc, 0)

    def test_init_seeds_trust_and_person_category(self):
        with tempfile.TemporaryDirectory() as t:
            w = _wiki(t)
            base_t1 = dc.load_profile("generic")["credibility_tier_1"][0]
            rc, out = _cli(["init", "--wiki", str(w), "--base", "generic",
                            "--slug", "cooking", "--description", "Home cooking",
                            "--person-category", "chefs",
                            "--trust", "https://www.SeriousEats.com/",
                            "--trust", "seriouseats.com",        # duplicate after normalizing
                            "--trust", base_t1])                 # already in base: skipped
            self.assertEqual(rc, 0)
            cfg = out["config"]
            self.assertEqual(cfg["domain"], {"slug": "cooking", "description": "Home cooking"})
            self.assertEqual(cfg["person_category"], "chefs")
            self.assertEqual(cfg["classifier"]["add"], {"credibility_tier_1": ["seriouseats.com"]})
            eff = dc.resolve(w, discover=False)
            self.assertEqual(eff["person_category"], "chefs")
            self.assertIn("seriouseats.com", eff["credibility_tier_1"])
            self.assertEqual(eff["credibility_tier_1"].count(base_t1), 1)

    def test_init_without_new_flags_keeps_old_shape(self):
        with tempfile.TemporaryDirectory() as t:
            w = _wiki(t)
            _, out = _cli(["init", "--wiki", str(w), "--base", "generic"])
            self.assertNotIn("person_category", out["config"])
            self.assertEqual(out["config"]["classifier"], {"add": {}, "remove": {}})
            self.assertEqual(dc.resolve(w, discover=False)["person_category"], "people")

    def test_init_rejects_bad_slugs(self):
        with tempfile.TemporaryDirectory() as t:
            w = _wiki(t)
            rc, out = _cli(["init", "--wiki", str(w), "--base", "generic", "--person-category", "Chefs & Cooks"])
            self.assertEqual(rc, 2)
            self.assertIn("kebab-case", out["error"])
            rc, _ = _cli(["init", "--wiki", str(w), "--base", "generic", "--slug", "My Domain"])
            self.assertEqual(rc, 2)
            self.assertFalse((w / ".meta" / "domain-config.json").exists())

    def test_reinit_keep_classifier_carries_layers(self):
        with tempfile.TemporaryDirectory() as t:
            w = _wiki(t)
            _cli(["init", "--wiki", str(w), "--base", "generic", "--trust", "a.example"])
            _cli(["add", "--wiki", str(w), "auth_required", "paywall.example"])
            _cli(["remove", "--wiki", str(w), "auth_required", "medium.com"])
            rc, _ = _cli(["init", "--wiki", str(w), "--base", "generic", "--keep-classifier"])
            self.assertEqual(rc, 2)  # needs --force
            rc, out = _cli(["init", "--wiki", str(w), "--base", "ai-tech", "--force",
                            "--keep-classifier", "--trust", "b.example", "--person-category", "people"])
            self.assertEqual(rc, 0)
            cls = out["config"]["classifier"]
            self.assertEqual(cls["add"]["credibility_tier_1"], ["a.example", "b.example"])
            self.assertEqual(cls["add"]["auth_required"], ["paywall.example"])
            self.assertEqual(cls["remove"]["auth_required"], ["medium.com"])
            eff = dc.resolve(w, discover=False)
            self.assertEqual(eff["base"], "ai-tech")
            self.assertNotIn("medium.com", eff["auth_required"])
            # plain --force still starts the layers from scratch
            _, out = _cli(["init", "--wiki", str(w), "--base", "generic", "--force"])
            self.assertEqual(out["config"]["classifier"], {"add": {}, "remove": {}})

    def test_normalize_host(self):
        self.assertEqual(dc.normalize_host("HTTPS://www.Example.org/papers/"), "example.org/papers")
        self.assertEqual(dc.normalize_host("*.edu"), "*.edu")

    def test_add_remove_round_trip(self):
        with tempfile.TemporaryDirectory() as t:
            w = _wiki(t)
            _cli(["init", "--wiki", str(w), "--base", "generic"])
            rc, out = _cli(["add", "--wiki", str(w), "auth_required", "paywall.example"])
            self.assertEqual((rc, out["changed"]), (0, True))
            rc, _ = _cli(["add", "--wiki", str(w), "auth_required", "paywall.example"])
            self.assertEqual(rc, 1)  # already present → no-op
            raw = json.loads((w / ".meta" / "domain-config.json").read_text(encoding="utf-8"))
            self.assertEqual(raw["classifier"]["add"]["auth_required"], ["paywall.example"])
            # removing a base entry records it in the remove layer
            rc, _ = _cli(["remove", "--wiki", str(w), "auth_required", "medium.com"])
            self.assertEqual(rc, 0)
            self.assertNotIn("medium.com", dc.resolve(w, discover=False)["auth_required"])
            # re-adding it clears the remove layer instead of duplicating
            _cli(["add", "--wiki", str(w), "auth_required", "medium.com"])
            raw = json.loads((w / ".meta" / "domain-config.json").read_text(encoding="utf-8"))
            self.assertNotIn("remove", {k for k, v in raw["classifier"].items() if v})
            # removing an added entry just drops it from the add layer
            _cli(["remove", "--wiki", str(w), "auth_required", "paywall.example"])
            raw = json.loads((w / ".meta" / "domain-config.json").read_text(encoding="utf-8"))
            self.assertEqual(raw["classifier"]["add"], {})

    def test_add_without_config_errors(self):
        with tempfile.TemporaryDirectory() as t:
            rc, out = _cli(["add", "--wiki", str(_wiki(t)), "auth_required", "x.example"])
            self.assertEqual(rc, 2)
            self.assertIn("init", out["error"])


class TestConsumers(unittest.TestCase):
    def test_classifier_loaders_follow_the_profile(self):
        cfg = {"base": "generic", "classifier": {"add": {"auth_required": ["paywall.example"],
                                                         "credibility_tier_1": ["primary.example"]}}}
        with tempfile.TemporaryDirectory() as t:
            w = _wiki(t, cfg)
            hp, ar = epm._load_lists(w)
            self.assertEqual(epm.classify("https://x.paywall.example/a", hp, ar)[0], "auth_required")
            tiers = epm._load_credibility_lists(w)
            self.assertEqual(epm.classify_credibility("https://primary.example/doc", tiers), "tier_1")
            self.assertEqual(epm.classify_credibility("https://anthropic.com/news", tiers), "unclassified")

    def test_verify_bucket_a_uses_person_category(self):
        with tempfile.TemporaryDirectory() as t:
            w = _wiki(t, {"base": "generic", "person_category": "chefs"})
            d = w / "pages" / "entities"
            d.mkdir(parents=True)
            for slug, cat in (("julia", "chefs"), ("ada", "ai-practitioners")):
                (d / f"{slug}.md").write_text(
                    f"---\ntype: entity\ncategory: {cat}\nverify: true\n---\nbody\n", encoding="utf-8")
            buckets = {r["page_slug"]: r["page_bucket"] for r in lvf._read_pages(w)}
            self.assertEqual(buckets, {"julia": "A", "ada": "B"})

    def test_lint_stale_days_from_lint_config(self):
        old = (date.today() - timedelta(days=40)).isoformat()
        newer = (date.today() - timedelta(days=10)).isoformat()
        pages = {"p": {"path": "pages/concepts/p.md", "type": "concepts",
                       "frontmatter": {"last_updated": old}, "body": ""},
                 "s": {"path": "pages/sources/s.md", "type": "sources",
                       "frontmatter": {"captured": newer}, "body": "[[p]]"}}
        self.assertEqual(lint_wiki.check_stale(pages), [])
        self.assertEqual(len(lint_wiki.check_stale(pages, 30)), 1)


class TestPromoPatternKey(unittest.TestCase):
    def test_add_validates_regex(self):
        with tempfile.TemporaryDirectory() as t:
            w = _wiki(t, {"base": "generic"})
            rc, out = _cli(["add", "--wiki", str(w), "promo_patterns", "jetzt (anmelden"])
            self.assertEqual(rc, 2)
            self.assertIn("invalid regex", out["error"])
            rc, out = _cli(["add", "--wiki", str(w), "promo_patterns", "jetzt anmelden"])
            self.assertEqual(rc, 0)
            self.assertIn("jetzt anmelden", dc.resolve(w, discover=False)["promo_patterns"])

class TestTemplates(unittest.TestCase):
    """`templates`: per-profile /wiki-init schema install (s158)."""

    def _install(self, base):
        tmp = tempfile.mkdtemp()
        root = Path(tmp) / "wiki"
        root.mkdir()
        rc, out = _cli(["templates", "--wiki", str(root), "--base", base])
        return root, rc, out

    def test_generic_gets_neutral_shared_files(self):
        root, rc, out = self._install("generic")
        self.assertEqual(rc, 0)
        self.assertEqual(set(out["installed"]), set(dc.SCHEMA_FILES))
        self.assertTrue(all("/" not in v for v in out["installed"].values()))
        for name in dc.SCHEMA_FILES:
            text = (root / name).read_text(encoding="utf-8").lower()
            for word in ("karpathy", "claude-code.md", "coding-agents", "kv-cache"):
                self.assertNotIn(word, text, f"{word} in {name}")
        self.assertEqual(lint_wiki.load_authoritative_categories(root), frozenset({"people", "general"}))

    def test_schema_consistent_after_install(self):
        for base in ("generic", "ai-tech"):
            root, rc, _ = self._install(base)
            self.assertEqual(rc, 0)
            self.assertNotIn("<DATE>", (root / "SCHEMA_CHANGELOG.md").read_text(encoding="utf-8"))
            self.assertEqual(lint_wiki.check_schema_doc_consistency(root), [], base)

    def test_ai_tech_gets_its_overrides(self):
        root, rc, out = self._install("ai-tech")
        self.assertEqual(rc, 0)
        self.assertEqual(out["installed"]["AGENTS.md"], "profiles/ai-tech/AGENTS.md")
        self.assertEqual(out["installed"]["WORKFLOWS.md"], "WORKFLOWS.md")
        self.assertIn("ai-practitioners", lint_wiki.load_authoritative_categories(root))

    def test_shared_and_override_differ_only_in_examples(self):
        shared = (dc.TEMPLATES_DIR / "AGENTS.md").read_text(encoding="utf-8").splitlines()
        ai = (dc.TEMPLATES_DIR / "profiles" / "ai-tech" / "AGENTS.md").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(shared), len(ai))
        self.assertLessEqual(sum(a != b for a, b in zip(shared, ai)), 12)

    def test_refuses_overwrite_and_unknown_base(self):
        root, rc, _ = self._install("generic")
        rc, out = _cli(["templates", "--wiki", str(root), "--base", "generic"])
        self.assertEqual(rc, 2)
        self.assertIn("refusing to overwrite", out["error"])
        fresh = Path(tempfile.mkdtemp())
        rc, out = _cli(["templates", "--wiki", str(fresh), "--base", "nope"])
        self.assertEqual(rc, 2)
        self.assertFalse(any(fresh.iterdir()))


if __name__ == "__main__":
    unittest.main()
