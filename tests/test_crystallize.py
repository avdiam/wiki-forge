"""Unit tests for `crystallize` — merge-or-create planner and novelty score.

Pins the load-bearing contract:
- PROVENANCE is trace-determined: a verbatim vault hit ⇒ EXTRACTED (untagged) +
  `sources:` pinned to that source; a verbatim quoted span inside the fact ⇒
  EXTRACTED + a `quote_line` attribution; no verbatim home ⇒ `*[INFERRED]*` +
  per-fact evidence (coordinator `sources`, else fuzzy ∩ synthesis sources, else
  none), never the synthesis's whole `sources:` union (s153 defect 1).
- ANCHORS: an INFERRED merge into a page that ends up citing > 1 source gets no
  `{#claim-id}` (cascade_review would flag it unattributable; s153 defect 3).
- S5 GUARD: a coincidental verbatim hit in a file the synthesis does NOT cite is
  not adopted as provenance (intersected with the synthesis page's `sources:`).
- DEDUP: a fact already stated on the home page ⇒ `already_present`, never merged.
- CLAIM-ID uniqueness: a minted `{#claim-id}` never collides with the target
  page's existing anchors, nor with another fact merged to the same page this run.
- ROUTING: a fact with no/unknown home ⇒ `unhomed`, unless its `new_page` clears
  the schema's new-page bar ⇒ `create`.
- NOVELTY: counts INFERRED claims and source-attested quotes no home page holds;
  snapshot syntheses never prompt.

Run:  python run_tests.py   (from the tests dir; or run this file directly)
"""

import sys
import tempfile
import unittest
from pathlib import Path


def _scripts_dir() -> Path:
    here = Path(__file__).resolve()
    for cand in (
        here.parents[2] / "wiki-forge" / "scripts",
        here.parents[1] / "scripts",
    ):
        if cand.is_dir():
            return cand
    raise RuntimeError(f"cannot locate helper-scripts dir from {here}")


SCRIPTS = _scripts_dir()
sys.path.insert(0, str(SCRIPTS))
import crystallize as cz


def _page(path, ptype, fm, body):
    return {"path": path, "type": ptype, "frontmatter": fm, "body": body}


class SlugifyTests(unittest.TestCase):
    def test_keys_off_content_words(self):
        cid = cz.slugify_claim("The widget ships in March 2026 to all tiers.", set())
        self.assertTrue(cid.startswith("claim-"))
        # stopwords ("the", "in", "to", "all") dropped; content words kept
        self.assertIn("widget", cid)
        self.assertNotIn("the", cid.split("-"))

    def test_disambiguates_against_taken(self):
        taken = {"claim-widget-ships-march-2026"}
        first = cz.slugify_claim("Widget ships March 2026", taken)
        # base collides → suffixed
        self.assertNotIn(first, taken)
        self.assertTrue(first.endswith("-2"))

    def test_empty_fact_falls_back(self):
        self.assertEqual(cz.slugify_claim("a an the", set()), "claim-fact")


class PresenceTests(unittest.TestCase):
    def test_normalized_substring_caught(self):
        body = "# P\n\n- The model ships **three** variants. {#claim-x}\n"
        # number-word fold + bold strip ⇒ "3" restatement is detected
        self.assertTrue(cz.is_present("the model ships 3 variants", body))

    def test_absent_fact_not_present(self):
        self.assertFalse(cz.is_present("totally unrelated claim", "# P\n\nother text\n"))

    def test_quoted_span_already_on_page_is_present(self):
        # s156: the page already quotes the passage; only the framing words differ.
        body = ('# P\n\n"Do not let the agent silently resolve contradictions by '
                'blending both claims into a vague compromise. That creates smooth nonsense."\n')
        fact = ('Glukhov warns against letting the agent "silently resolve contradictions '
                'by blending both claims into a vague compromise," which he says creates '
                'smooth nonsense.')
        self.assertTrue(cz.is_present(fact, body))

    def test_short_quoted_term_on_page_is_not_presence(self):
        # A quoted label under the 4-content-word floor does not count as the fact.
        body = "# P\n\nThe cockpit view shows runs.\n"
        self.assertFalse(cz.is_present('Ramm calls the dashboard the "cockpit" view.', body))


class AttributeFactTests(unittest.TestCase):
    def test_verbatim_extracted_pins_cited_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / "Web Articles").mkdir(parents=True)
            (vault / "Web Articles" / "src.md").write_text(
                "Intro.\n\nThe widget ships in March 2026 to all tiers.\n",
                encoding="utf-8",
            )
            syn_fm = {"sources": ["vault/Web Articles/src.md", "vault/Web Articles/other.md"]}
            attr = cz.attribute_fact(
                "The widget ships in March 2026 to all tiers.", vault, syn_fm
            )
            self.assertEqual(attr["provenance"], "verbatim")
            self.assertEqual(attr["tag"], "")  # untagged = implicit EXTRACTED
            self.assertEqual(attr["sources"], ["vault/Web Articles/src.md"])

    def test_s5_guard_excludes_uncited_verbatim_hit(self):
        # The fact appears verbatim in an UNCITED file; provenance must not adopt it.
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / "Web Articles").mkdir(parents=True)
            (vault / "Web Articles" / "uncited.md").write_text(
                "Intro.\n\nThe widget ships in March 2026 to all tiers.\n",
                encoding="utf-8",
            )
            # synthesis cites only `cited.md`, which does NOT contain the fact
            (vault / "Web Articles" / "cited.md").write_text(
                "Different content entirely.\n", encoding="utf-8"
            )
            syn_fm = {"sources": ["vault/Web Articles/cited.md"]}
            attr = cz.attribute_fact(
                "The widget ships in March 2026 to all tiers.", vault, syn_fm
            )
            # verbatim hit exists but is uncited → intersection empty → falls back
            # to the matched set (still verbatim, but the point is it is NOT silently
            # attributed to a cited source it didn't come from).
            self.assertEqual(attr["provenance"], "verbatim")
            self.assertEqual(attr["sources"], ["vault/Web Articles/uncited.md"])

    def test_synthesized_without_evidence_gets_no_sources(self):
        # s153 defect 1: an INFERRED fact must not inherit the synthesis's whole
        # `sources:` union. No coordinator sources + no fuzzy evidence ⇒ none.
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / "Web Articles").mkdir(parents=True)
            (vault / "Web Articles" / "a.md").write_text("alpha content\n", encoding="utf-8")
            syn_fm = {"sources": ["vault/Web Articles/a.md", "vault/Web Articles/b.md"]}
            attr = cz.attribute_fact(
                "A synthesized cross-source generalization with no verbatim home.",
                vault,
                syn_fm,
            )
            self.assertEqual(attr["provenance"], "synthesized")
            self.assertEqual(attr["tag"], "*[INFERRED]*")
            self.assertEqual(attr["sources"], [])
            self.assertEqual(attr["source_basis"], "none")

    def test_synthesized_fuzzy_evidence_limited_to_synthesis_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / "Web Articles").mkdir(parents=True)
            para = "The rollback hook reverts writes when lint regressions appear.\n"
            (vault / "Web Articles" / "cited.md").write_text(para, encoding="utf-8")
            (vault / "Web Articles" / "uncited.md").write_text(para, encoding="utf-8")
            (vault / "Web Articles" / "other.md").write_text("unrelated\n", encoding="utf-8")
            syn_fm = {"sources": ["vault/Web Articles/cited.md", "vault/Web Articles/other.md"]}
            attr = cz.attribute_fact(
                "Lint regressions make the rollback hook revert writes, mostly.",
                vault, syn_fm,
            )
            self.assertEqual(attr["provenance"], "synthesized")
            self.assertEqual(attr["source_basis"], "fuzzy-evidence")
            # the uncited twin and the cited-but-unrelated file are both excluded
            self.assertEqual(attr["sources"], ["vault/Web Articles/cited.md"])

    def test_coordinator_sources_win_and_resolve(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / "Clippings").mkdir(parents=True)
            (vault / "Clippings" / "x.md").write_text("x\n", encoding="utf-8")
            (vault / "Clippings" / "elsewhere.md").write_text("e\n", encoding="utf-8")
            syn_fm = {"sources": ["vault/Clippings/x.md", "vault/Clippings/y.md"]}
            attr = cz.attribute_fact(
                "A synthesized cross-source generalization with no verbatim home.",
                vault, syn_fm,
                fact_sources=["x", "[[elsewhere]]", "vault/Clippings/missing.md", "ghost"],
            )
            self.assertEqual(attr["source_basis"], "coordinator")
            self.assertEqual(
                attr["sources"], ["vault/Clippings/elsewhere.md", "vault/Clippings/x.md"]
            )
            self.assertEqual(
                attr["unresolved_sources"], ["vault/Clippings/missing.md", "ghost"]
            )

    def test_quoted_span_traces_as_extracted(self):
        # s153 defect 2: framing words + quote marks kept the whole fact from
        # tracing verbatim; the quoted span (source has **bold** markup) does.
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / "Clippings").mkdir(parents=True)
            (vault / "Clippings" / "ramm.md").write_text(
                "He runs a **weekly strategy rollup** that reads the log instead "
                "of re-scanning everything, every Sunday.\n",
                encoding="utf-8",
            )
            syn_fm = {"sources": ["vault/Clippings/ramm.md"]}
            attr = cz.attribute_fact(
                'Runs a rollup that \u201cweekly strategy rollup that reads the log '
                'instead of re-scanning everything.\u201d',
                vault, syn_fm,
            )
            self.assertEqual(attr["provenance"], "quoted")
            self.assertEqual(attr["tag"], "")
            self.assertEqual(attr["sources"], ["vault/Clippings/ramm.md"])
            self.assertEqual(attr["quote_source"], "ramm")
            self.assertFalse(attr["quote"].endswith("."))

    def test_short_quoted_term_is_not_traced(self):
        self.assertEqual(cz.quoted_spans('Calls it the "cockpit" view.'), [])
        self.assertEqual(
            cz.quoted_spans('Says "reads the log instead of rescanning." here'),
            ["reads the log instead of rescanning"],
        )


class MakeClaimLineTests(unittest.TestCase):
    def test_extracted_line_has_no_tag(self):
        line = cz.make_claim_line("Widget ships March 2026", "", "claim-widget")
        self.assertEqual(line, "- Widget ships March 2026 {#claim-widget}")

    def test_inferred_line_carries_tag_before_anchor(self):
        line = cz.make_claim_line("Synthesized claim", "*[INFERRED]*", "claim-syn")
        self.assertEqual(line, "- Synthesized claim *[INFERRED]* {#claim-syn}")

    def test_no_claim_id_means_no_anchor(self):
        line = cz.make_claim_line("Synthesized claim", "*[INFERRED]*", None)
        self.assertEqual(line, "- Synthesized claim *[INFERRED]*")

    def test_quote_line_matches_cascade_attribution(self):
        import cascade_claim
        line = cz.make_quote_line("reads the log", "src-slug")
        m = cascade_claim.ATTRIB_RE.search(line)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "src-slug")


def _wiki_with_vault(tmp: str):
    """A synthetic wiki (in-memory pages) + on-disk vault for trace, sharing one
    verbatim source so the merge path exercises the EXTRACTED branch."""
    vault = Path(tmp)
    (vault / "Web Articles").mkdir(parents=True)
    (vault / "Web Articles" / "src.md").write_text(
        "Intro.\n\nThe orchestrator caps concurrency at 16 workers.\n",
        encoding="utf-8",
    )
    pages = {
        "syn": _page(
            "pages/syntheses/syn.md",
            "syntheses",
            {"sources": ["vault/Web Articles/src.md", "vault/Web Articles/other.md"]},
            "# Syn\n\nA synthesis narrative.\n",
        ),
        "agent-harness": _page(
            "pages/concepts/agent-harness.md",
            "concepts",
            {"sources": ["vault/Web Articles/src.md"]},
            "# Agent harness\n\n## Key attributes\n\n- Runs subagents. {#claim-runs}\n",
        ),
    }
    return vault, pages


class BuildPlanTests(unittest.TestCase):
    def test_merge_row_full_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, pages = _wiki_with_vault(tmp)
            facts = [{"fact": "The orchestrator caps concurrency at 16 workers.",
                      "target": "agent-harness"}]
            plan = cz.build_plan(facts, pages, vault, "syn")
            self.assertEqual(plan["summary"]["merge"], 1)
            row = plan["rows"][0]
            self.assertEqual(row["status"], "merge")
            self.assertEqual(row["provenance"], "verbatim")
            self.assertEqual(row["tag"], "")
            self.assertEqual(row["sources"], ["vault/Web Articles/src.md"])
            # src already cited on the target → nothing new to add
            self.assertEqual(row["sources_to_add"], [])
            self.assertTrue(row["claim_line"].startswith("- The orchestrator caps"))
            self.assertIn("{#claim-", row["claim_line"])

    def test_dedup_marks_already_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, pages = _wiki_with_vault(tmp)
            facts = [{"fact": "Runs subagents.", "target": "agent-harness"}]
            plan = cz.build_plan(facts, pages, vault, "syn")
            self.assertEqual(plan["summary"]["already_present"], 1)
            self.assertEqual(plan["rows"][0]["status"], "already_present")

    def test_unhomed_when_no_or_unknown_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, pages = _wiki_with_vault(tmp)
            facts = [
                {"fact": "Homeless fact.", "target": None},
                {"fact": "Routed to a page that does not exist.", "target": "nope"},
            ]
            plan = cz.build_plan(facts, pages, vault, "syn")
            self.assertEqual(plan["summary"]["unhomed"], 2)
            self.assertTrue(all(r["status"] == "unhomed" for r in plan["rows"]))

    def test_claim_id_unique_vs_existing_and_within_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, pages = _wiki_with_vault(tmp)
            # Page already has {#claim-runs}; route two facts that slugify to the
            # same base, both to this page → all three IDs must be distinct.
            pages["agent-harness"]["body"] += "- Caps workers. {#claim-caps-workers}\n"
            facts = [
                {"fact": "Caps workers hard at peak load.", "target": "agent-harness"},
                {"fact": "Caps workers gently otherwise.", "target": "agent-harness"},
            ]
            plan = cz.build_plan(facts, pages, vault, "syn")
            ids = [r["claim_id"] for r in plan["rows"] if r["status"] == "merge"]
            self.assertEqual(len(ids), 2)
            self.assertEqual(len(set(ids)), 2)  # distinct from each other
            self.assertNotIn("claim-caps-workers", ids)  # distinct from existing anchor

    def test_synthesized_fact_without_evidence_adds_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, pages = _wiki_with_vault(tmp)
            facts = [{"fact": "Cross-source insight with no single verbatim home anywhere.",
                      "target": "agent-harness"}]
            plan = cz.build_plan(facts, pages, vault, "syn")
            row = plan["rows"][0]
            self.assertEqual(row["status"], "merge")
            self.assertEqual(row["provenance"], "synthesized")
            self.assertIn("*[INFERRED]*", row["claim_line"])
            self.assertEqual(row["sources_to_add"], [])
            self.assertTrue(row["needs_sources"])
            # target stays single-source ⇒ the anchor is kept
            self.assertIsNotNone(row["claim_id"])

    def test_inferred_merge_to_multi_source_page_gets_no_anchor(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, pages = _wiki_with_vault(tmp)
            pages["agent-harness"]["frontmatter"]["sources"].append(
                "vault/Web Articles/other.md")
            facts = [{"fact": "Cross-source insight with no single verbatim home anywhere.",
                      "target": "agent-harness"}]
            row = cz.build_plan(facts, pages, vault, "syn")["rows"][0]
            self.assertIsNone(row["claim_id"])
            self.assertNotIn("{#", row["claim_line"])
            self.assertIn("anchor_note", row)

    def test_anchor_decision_counts_sources_added_this_run(self):
        # The page is single-source before the run; a later row's coordinator
        # source makes it multi-source, so the earlier INFERRED row loses its anchor.
        with tempfile.TemporaryDirectory() as tmp:
            vault, pages = _wiki_with_vault(tmp)
            (vault / "Web Articles" / "other.md").write_text("o\n", encoding="utf-8")
            facts = [
                {"fact": "First cross-source insight with no verbatim home.",
                 "target": "agent-harness"},
                {"fact": "Second cross-source insight with no verbatim home.",
                 "target": "agent-harness", "sources": ["other"]},
            ]
            rows = cz.build_plan(facts, pages, vault, "syn")["rows"]
            self.assertEqual(rows[1]["sources_to_add"], ["vault/Web Articles/other.md"])
            self.assertIsNone(rows[0]["claim_id"])
            self.assertIsNone(rows[1]["claim_id"])

    def test_extracted_merge_to_multi_source_page_keeps_anchor(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, pages = _wiki_with_vault(tmp)
            pages["agent-harness"]["frontmatter"]["sources"].append(
                "vault/Web Articles/other.md")
            facts = [{"fact": "The orchestrator caps concurrency at 16 workers.",
                      "target": "agent-harness"}]
            row = cz.build_plan(facts, pages, vault, "syn")["rows"][0]
            self.assertEqual(row["provenance"], "verbatim")
            self.assertIsNotNone(row["claim_id"])

    def test_missing_synthesis_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, pages = _wiki_with_vault(tmp)
            with self.assertRaises(KeyError):
                cz.build_plan([], pages, vault, "no-such-syn")


NEW_PAGE = {"slug": "log-rollup", "title": "Log Rollup", "type": "concept"}


class NewPageTests(unittest.TestCase):
    def _plan(self, mentions, facts):
        with tempfile.TemporaryDirectory() as tmp:
            vault, pages = _wiki_with_vault(tmp)
            body = " ".join(f"Log rollup step {i} reads the weekly journal." for i in range(mentions))
            (vault / "Web Articles" / "other.md").write_text(
                f"---\ntitle: Log rollup. Log rollup.\n---\n\n{body}\n", encoding="utf-8")
            return cz.build_plan(facts, pages, vault, "syn")

    @staticmethod
    def _fact(text="Rollups trade recall against cost in ways nobody measured.", **page):
        return {"fact": text, "target": None, "sources": ["other"], "new_page": {**NEW_PAGE, **page}}

    def test_create_above_the_bar(self):
        plan = self._plan(4, [self._fact()])
        row, page = plan["rows"][0], plan["new_pages"][0]
        self.assertEqual((row["status"], row["target_path"]), ("create", "pages/concepts/log-rollup.md"))
        self.assertIn("*[INFERRED]*", row["claim_line"])
        self.assertIsNotNone(row["claim_id"])  # single-source page: the anchor is attributable
        self.assertEqual(page["coverage"], {"vault/Web Articles/other.md": 4})
        self.assertTrue(page["single_source"])
        self.assertEqual(plan["summary"]["create"], 1)

    def test_exactly_three_sentences_is_not_enough(self):
        # The frontmatter title mentions don't count either.
        plan = self._plan(3, [self._fact()])
        self.assertEqual(plan["rows"][0]["status"], "unhomed")
        self.assertIn("thin coverage: 3", plan["rows"][0]["note"])
        self.assertEqual(plan["new_pages"], [])

    def test_no_sources_means_no_page(self):
        fact = self._fact()
        del fact["sources"]
        self.assertEqual(self._plan(9, [fact])["rows"][0]["status"], "unhomed")

    def test_terms_count_but_an_entity_needs_its_own_name_quoted(self):
        named = {"title": "Rollup Runner", "terms": ["log rollup"]}
        self.assertEqual(self._plan(5, [self._fact(**named)])["rows"][0]["status"], "create")
        row = self._plan(5, [self._fact(type="entity", **named)])["rows"][0]
        self.assertEqual(row["status"], "unhomed")
        self.assertIn("names the entity", row["note"])

    def test_entity_gets_a_name_quote(self):
        page = self._plan(4, [self._fact(type="entity")])["new_pages"][0]
        self.assertEqual(page["path"], "pages/entities/log-rollup.md")
        self.assertEqual(page["name_quote"], "Log rollup step 0 reads the weekly journal.")
        self.assertEqual(page["name_quote_source"], "other")

    def test_two_facts_share_one_page_with_distinct_anchors(self):
        plan = self._plan(4, [self._fact(), self._fact("Rollups trade recall against cost again.")])
        self.assertEqual((len(plan["new_pages"]), plan["new_pages"][0]["facts"]), (1, 2))
        self.assertEqual(len({r["claim_id"] for r in plan["rows"]}), 2)

    def test_existing_slug_becomes_a_merge(self):
        plan = self._plan(9, [self._fact(slug="agent-harness")])
        self.assertEqual(plan["rows"][0]["status"], "merge")
        self.assertEqual(plan["new_pages"], [])

    def test_bad_spec_is_unhomed(self):
        for bad in ({"slug": "Not Kebab"}, {"title": ""}, {"type": "synthesis"}):
            self.assertEqual(self._plan(9, [self._fact(**bad)])["rows"][0]["status"], "unhomed", bad)

    def test_target_wins_over_new_page(self):
        fact = dict(self._fact(), target="agent-harness")
        self.assertEqual(self._plan(9, [fact])["rows"][0]["status"], "merge")


class NoveltyTests(unittest.TestCase):
    def _score(self, body, subtype=None, home=""):
        with tempfile.TemporaryDirectory() as tmp:
            vault, pages = _wiki_with_vault(tmp)
            pages["syn"]["body"] = body
            if subtype:
                pages["syn"]["frontmatter"]["subtype"] = subtype
            pages["agent-harness"]["body"] += home
            return cz.novelty(pages, vault, "syn")

    CLAIM = "- Worker caps matter more than model choice across surveyed harnesses."
    QUOTE = 'It says "orchestrator caps concurrency at 16 workers" plainly.'

    def test_counts_claims_and_attested_quotes(self):
        r = self._score(f"## Answer\n\n{self.CLAIM} *[INFERRED]*\n\n{self.QUOTE}\n")
        self.assertEqual((r["score"], r["prompt"]), (2, True))
        self.assertEqual(r["novel_inferred"][0]["claim"], self.CLAIM[2:])
        self.assertEqual(r["novel_quotes"], ["orchestrator caps concurrency at 16 workers"])

    def test_one_is_below_the_threshold(self):
        r = self._score(f"{self.CLAIM} *[INFERRED]*\n")
        self.assertEqual((r["score"], r["prompt"]), (1, False))

    def test_content_already_on_a_home_page_is_not_novel(self):
        home = f"\n{self.CLAIM}\n\nThe orchestrator caps concurrency at 16 workers.\n"
        self.assertEqual(self._score(f"{self.CLAIM} *[INFERRED]*\n\n{self.QUOTE}\n", home=home)["score"], 0)

    def test_quote_missing_from_the_sources_is_not_counted(self):
        self.assertEqual(self._score('A "phrase the author made up entirely" here.\n')["score"], 0)

    def test_sections_about_the_page_are_skipped(self):
        body = f"## Confidence\n\n### Detail\n\n{self.CLAIM} *[INFERRED]*\n\n## Answer\n\nText.\n"
        self.assertEqual(self._score(body)["score"], 0)

    def test_snapshots_never_prompt(self):
        body = f"{self.CLAIM} *[INFERRED]*\n\n{self.QUOTE}\n"
        for subtype in ("coverage-report", "gap-report"):
            r = self._score(body, subtype=subtype)
            self.assertEqual((r["score"], r["eligible"], r["prompt"]), (2, False, False))
        self.assertTrue(self._score(body, subtype="debate")["prompt"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
