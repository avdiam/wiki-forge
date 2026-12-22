"""Tests for `page_outline.py` — section outlines of large pages (script audit tail (a), s147).

Pins: frontmatter, intro and every H2 get 1-based inclusive line ranges that
tile the file; H3+ headings are counted under their H2 with the last one's line
kept; headings inside code fences are ignored; pages under the size gate are
listed as "read in full"; an unknown slug is reported without blocking the rest.

Run:  python run_tests.py   (from the tests dir; or run this file directly)
"""

import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path


def _scripts_dir() -> Path:
    here = Path(__file__).resolve()
    for cand in (here.parents[2] / "wiki-forge" / "scripts", here.parents[1] / "scripts"):
        if cand.is_dir():
            return cand
    raise RuntimeError(f"cannot locate helper-scripts dir from {here}")


sys.path.insert(0, str(_scripts_dir()))
import page_outline  # noqa: E402

PAGE = """---
title: "Hub"
type: concept
---

# Hub

## Definition
Text.

## Evidence

### From A
a

```markdown
## Not a heading
### Nor this
```

### From B
b

## Related
- [[x]]
"""


class OutlineTests(unittest.TestCase):
    def setUp(self):
        self.segs = page_outline.outline(PAGE)

    def test_segments_tile_the_file(self):
        n = len(PAGE.splitlines())
        self.assertEqual(self.segs[0][0], 1)
        self.assertEqual(self.segs[-1][1], n)
        for a, b in zip(self.segs, self.segs[1:]):
            self.assertEqual(a[1] + 1, b[0])

    def test_labels_and_ranges(self):
        rows = [(s, e, label) for s, e, label, *_ in self.segs]
        self.assertEqual(rows[0], (1, 4, "frontmatter"))
        self.assertEqual(rows[1][2], "(intro)")
        self.assertEqual([r[2] for r in rows[2:]], ["## Definition", "## Evidence", "## Related"])
        self.assertEqual(rows[2][0], 8)

    def test_subsections_counted_and_fences_ignored(self):
        ev = next(x for x in self.segs if x[2] == "## Evidence")
        self.assertEqual(ev[4], 2)  # From A, From B; fenced headings skipped
        lines = PAGE.splitlines()
        self.assertEqual(lines[ev[5] - 1], "### From B")

    def test_chars_sum_to_file(self):
        self.assertEqual(sum(x[3] for x in self.segs), len(PAGE))

    def test_no_frontmatter(self):
        segs = page_outline.outline("# T\n\n## A\nx\n")
        self.assertEqual([x[2] for x in segs], ["(intro)", "## A"])
        self.assertEqual(segs[0][:2], (1, 2))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wiki = Path(self.tmp.name)
        for t in ("concepts", "entities"):
            (self.wiki / "pages" / t).mkdir(parents=True)
        (self.wiki / "pages" / "concepts" / "hub.md").write_text(PAGE, encoding="utf-8")
        (self.wiki / "pages" / "entities" / "tiny.md").write_text("---\nt: 1\n---\n# Tiny\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = page_outline.main([str(self.wiki), *args])
        return code, buf.getvalue()

    def test_gate_and_missing(self):
        code, out = self.run_cli("hub", "tiny", "nope", "pages/concepts/hub.md", "--min-chars", "100")
        self.assertEqual(code, 0)
        head = out.splitlines()[0]
        self.assertIn("1 large (>= 100 chars)", head)  # path ref deduplicated
        self.assertIn("read in full: tiny", head)
        self.assertIn("NOT FOUND: nope", head)
        self.assertIn("hub  pages/concepts/hub.md", out)
        self.assertIn("## Evidence", out)
        self.assertIn("[2 ###, last at", out)

    def test_default_gate_lists_small_pages_only(self):
        code, out = self.run_cli("hub", "tiny")
        self.assertEqual(out.strip(), "page_outline: 0 large (>= 20000 chars); read in full: hub, tiny")

    def test_non_cp1252_heading(self):
        """A heading cp1252 can't encode must not crash a Windows console run."""
        (self.wiki / "pages" / "concepts" / "arrow.md").write_text(
            "# T\n\n## Ask \u2192 allow\nx\n", encoding="utf-8")
        r = subprocess.run(
            [sys.executable, page_outline.__file__, str(self.wiki), "arrow", "--min-chars", "1"],
            capture_output=True, env={**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"})
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        self.assertIn("## Ask \u2192 allow", r.stdout.decode("utf-8"))

    def test_bad_wiki(self):
        with redirect_stdout(io.StringIO()):
            import contextlib
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(page_outline.main([str(self.wiki / "nowhere"), "hub"]), 1)


if __name__ == "__main__":
    unittest.main()
