#!/usr/bin/env python3
"""Append one row to wiki/.meta/crystallize_log.jsonl.

Called through `close_operation.py crystallize`: one row per crystallize
decision, including a declined offer. Declines are the point: they are the only
evidence that the novelty threshold (`crystallize.NOVELTY_PROMPT_MIN`) fires too
easily. A filing that scored below the threshold writes no row; its score can be
recomputed from git at the filing commit.

Row schema:
    {
      "timestamp": "2026-12-24T14:30:21",
      "synthesis": "finch-beak-variation",
      "trigger": "prompt",            # prompt | flag | manual
      "action": "applied",            # applied | declined | cancelled | no_facts
      "novelty_score": 3, "novel_inferred": 2, "novel_quotes": 1,
      "facts_proposed": 4, "merged": 2, "created": 1,
      "pages_created": ["beak-depth"],
      "already_present": 0, "unhomed": 1,
      "commit_hash": "a1b2c3d"
    }

`trigger`: `prompt` = the user answered /wiki-query's offer, `flag` =
`/wiki-query --crystallize`, `manual` = `/wiki-crystallize <slug>`.
`action`: `declined` = the offer was turned down, `cancelled` = the fact table
was, `no_facts` = nothing survived extraction and dedup.
`merged` and `created` count facts written to existing and to new pages.
Counts are null when the run stopped before the planner; `commit_hash` is null
unless `applied`.

Usage:
    python append_crystallize_log.py --wiki <wiki-root> --synthesis <slug> \\
        --trigger prompt --action declined --novelty-score 3
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime

from _log_writer import append_jsonl, optional_int, optional_str, resolve_wiki_root, split_slugs

TRIGGERS = ("prompt", "flag", "manual")
ACTIONS = ("applied", "declined", "cancelled", "no_facts")
COUNTS = ("novelty_score", "novel_inferred", "novel_quotes", "facts_proposed",
          "merged", "created", "already_present", "unhomed")


def add_row_args(p: argparse.ArgumentParser) -> None:
    """The row's own flags, shared with `close_operation.py crystallize`."""
    p.add_argument("--synthesis", required=True, help="Synthesis page slug")
    p.add_argument("--trigger", required=True, choices=TRIGGERS)
    p.add_argument("--action", required=True, choices=ACTIONS)
    for name in COUNTS:
        p.add_argument("--" + name.replace("_", "-"), type=optional_int, default=None)
    p.add_argument("--pages-created", type=split_slugs, default=[], help="Comma-separated slugs")
    p.add_argument("--commit-hash", type=optional_str, default=None, help="Required with --action applied")


def row_error(args: argparse.Namespace) -> str | None:
    if args.action == "applied" and not args.commit_hash:
        return "--action applied needs --commit-hash"
    if args.action != "applied" and (args.commit_hash or args.merged or args.created):
        return f"--action {args.action} wrote nothing: drop --commit-hash, --merged and --created"
    if bool(args.created) != bool(args.pages_created):
        return "--created and --pages-created go together"
    return None


def build_row(args: argparse.Namespace) -> dict:
    row = {"timestamp": datetime.now().isoformat(timespec="seconds"), "synthesis": args.synthesis,
           "trigger": args.trigger, "action": args.action}
    row.update({name: getattr(args, name) for name in COUNTS})
    row["pages_created"] = args.pages_created
    row["commit_hash"] = args.commit_hash
    return row


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--wiki", required=True, help="Path to the wiki root")
    add_row_args(p)
    args = p.parse_args(argv)
    error = row_error(args)
    if error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    wiki_root = resolve_wiki_root(args.wiki)
    if wiki_root is None:
        return 2
    log_path = wiki_root / ".meta" / "crystallize_log.jsonl"
    append_jsonl(log_path, build_row(args))
    print(f"appended 1 row to {log_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
