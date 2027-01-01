#!/usr/bin/env python3
"""Close an ingest's write phase in one call: index, commit, log, backfills, lint.

Replaces the wiki-ingestor's steps 4–6 (`update_index.py`, `git add`,
`git commit`, `git log -1`, `append_log.py`, the telemetry backfills and the
mechanical `lint_wiki.py` run): five to nine Bash calls and hand-typed
Created/Updated lists become one call (script audit #8, s142).

    python ingest_commit.py <wiki> --source "vault/Web Articles/2026-04-15-foo.md" \
        --title "Source title" --paths pages/sources/2026-04-15-foo.md pages/concepts/bar.md \
        [--contradictions N] [--verify-decision slug=Y|P|N ...] \
        [--contradiction-outcome "slug-a|slug-b=a_wins|b_wins|both_stand|defer" ...] \
        [--trailer "Co-Authored-By: ..."] [--rollback | --allow-structural] [--auto] [--no-lint]

What it does, in order:
0. Structural gate: compares the wiki at HEAD with HEAD + `--paths` (exactly
   what the commit would contain) and stops with exit 4 if the ingest adds a
   broken link, orphan, claim-ID issue, one-way contradiction, unresolved typed
   link or missing source file. Issues that were already there, and the user's
   own uncommitted pages, never count against the ingest. With `--rollback` a
   failed gate also restores the listed pages to HEAD (new ones are removed),
   after copying them to a temp folder. `--allow-structural` skips the gate.
1. Regenerates the split indexes (`update_index.py`).
2. Classifies each `--paths` entry as created (not in HEAD), updated, or removed
   (in HEAD, gone from disk), so the lists are derived, never typed. A rename
   is the old and the new path, both listed; `git mv` and a plain move both work.
3. Stages exactly the write list + the index outputs + the raw source and
   commits **only those paths** (`git commit -- <paths>`), so unrelated changes
   the user had staged stay out of the ingest commit. Never `git add .`.
4. Appends the `log.md` entry with the real short hash. `--auto` marks the
   commit body and this entry with `Approval: auto` (no human reviewed the plan).
5. Runs the post-commit telemetry backfills for any verify-clearing /
   contradiction-resolution decisions (post-commit on purpose: a
   late-contradiction rollback never reaches here, so no phantom stamps).
6. Runs `lint_wiki.py --log-mechanical --commit <hash>` and prints its summary.

The `log.md` entry and the mechanical `lint_log` row stay uncommitted; the
coordinator's `close_operation.py ingest` commits them with the telemetry row.

Output: a short header (`Commit:`, `Created:`, `Updated:`, `Removed:` if any, per-step status),
then the lint summary. Exit codes: 0 = all done; 1 = nothing committed (bad
input, index or git failure; the working tree is as the agent left it);
3 = committed, but a post-commit step (log, backfill, lint) failed — the
header names it; 4 = nothing committed, the structural gate failed (each new
issue is listed with its fix; with `--rollback`, the pages are back at HEAD).
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import lint_wiki
from frontmatter import parse_frontmatter

SCRIPTS = Path(__file__).resolve().parent
INDEX_OUTPUTS = ["pages/indexes", ".meta/categories-index.json", ".meta/index_stats.json"]
VERIFY_DECISIONS = {"Y", "P", "N"}
CONTRA_OUTCOMES = {"a_wins", "b_wins", "both_stand", "defer"}
AUTO_MARK = "Approval: auto"  # `git log --grep` target in the wiki-ingest skill's auto-mode.md


class InputError(Exception):
    pass


def run(cmd: list, cwd: Path | None = None) -> subprocess.CompletedProcess:
    # stdin=DEVNULL: an inherited invalid stdin handle makes Windows children fail with WinError 6 (s141).
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", stdin=subprocess.DEVNULL)


def git(wiki: Path, *args: str) -> str:
    r = run(["git", "-C", str(wiki), *args])
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:2])}: {(r.stderr or r.stdout).strip()}")
    return r.stdout


def script(name: str, *argv: str) -> subprocess.CompletedProcess:
    return run([sys.executable, str(SCRIPTS / name), *argv])


def normalize_paths(wiki: Path, raw: list) -> list:
    """Wiki-relative POSIX page paths, deduplicated in order; reject anything outside pages/.

    A path gone from disk is accepted if HEAD has it: the ingest removes that page (a rename's old name).
    """
    out = []
    for p in raw:
        for part in p.split(","):
            part = part.strip().strip('"').replace("\\", "/")
            if not part:
                continue
            path = Path(part)
            if path.is_absolute():
                try:
                    part = path.resolve().relative_to(wiki).as_posix()
                except ValueError:
                    raise InputError(f"path outside the wiki: {p}")
            part = part.removeprefix("./")
            if part.startswith("wiki/"):
                part = part[len("wiki/"):]
            if not part.startswith("pages/") or part.startswith("pages/indexes/") or ".." in Path(part).parts:
                raise InputError(f"not a wiki page path (expected pages/<type>/<slug>.md): {p}")
            if not (wiki / part).is_file() and head_text(wiki, part) is None:
                raise InputError(f"no such page: {part}")
            if part not in out:
                out.append(part)
    if not out:
        raise InputError("--paths is empty")
    return out


def parse_pairs(raw: list, allowed: set, flag: str) -> list:
    out = []
    for item in raw:
        key, sep, val = item.rpartition("=")
        key, val = key.strip(), val.strip()
        if not sep or not key or val not in allowed:
            raise InputError(f"{flag} {item!r}: expected <key>=<{'|'.join(sorted(allowed))}>")
        out.append((key, val))
    return out


def source_abspath(wiki: Path, source: str) -> Path:
    top = Path(git(wiki, "rev-parse", "--show-toplevel").strip())
    src = Path(source.strip().strip('"'))
    src = src if src.is_absolute() else top / src
    if not src.is_file():
        raise InputError(f"no such source file: {source}")
    return src.resolve()


# ---- structural gate

def head_text(wiki: Path, path: str) -> str | None:
    """The page as committed at HEAD, or None if HEAD doesn't have it."""
    r = run(["git", "-C", str(wiki), "show", f"HEAD:./{path}"])
    return r.stdout if r.returncode == 0 else None


def with_head_versions(wiki: Path, pages: dict, paths: list) -> dict:
    """Copy of `pages` with each of `paths` put back to its HEAD version (dropped if HEAD lacks it)."""
    out = dict(pages)
    for path in paths:
        slug = Path(path).stem
        if out.get(slug, {}).get("path") == path:
            del out[slug]
        text = head_text(wiki, path)
        if text is not None:
            out[slug] = {"path": path, "type": Path(path).parent.name,
                         "frontmatter": parse_frontmatter(text), "body": text}
    return out


def unlisted_dirty(wiki: Path, paths: list) -> list:
    """Uncommitted pages (edited, deleted or new) that are not part of this ingest's `paths`."""
    dirty = git(wiki, "diff", "--name-only", "--no-renames", "--relative", "-z", "HEAD", "--", "pages").split("\0")
    dirty += git(wiki, "ls-files", "--others", "--exclude-standard", "-z", "--", "pages").split("\0")
    page_dirs = {f"pages/{t}" for t in lint_wiki.PAGE_TYPES}
    return [p for p in dirty if p.endswith(".md") and p not in paths and Path(p).parent.as_posix() in page_dirs]


def structural_regressions(wiki: Path, paths: list) -> tuple[dict, dict]:
    """(new issues by check, working-tree pages): what committing `paths` would add to HEAD."""
    disk = lint_wiki.collect_pages(wiki)
    after = with_head_versions(wiki, disk, unlisted_dirty(wiki, paths))
    before = with_head_versions(wiki, after, paths)
    vault = lint_wiki._find_vault_dir(wiki)
    old, new = (lint_wiki.structural_issues(p, vault) for p in (before, after))
    found = {k: sorted(new[k] - old[k]) for k in new if new[k] - old[k]}
    if len(paths) == 1:  # a lone source page: no other page in the approved plan could link it
        found.pop("orphans", None)
    return found, disk


def fix_hint(check: str, item: tuple, paths: list, disk: dict) -> str:
    if check in ("broken_links", "invalid_typed_links"):
        target = item[-1]
        name = target.strip("\\ ").replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".md")
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        if target in disk:
            return f"add {disk[target]['path']} to --paths (it exists but is not in this commit)"
        removed = next((p for p in paths if Path(p).stem == slug), None)
        if removed and slug not in disk:
            return f"repoint the link: this ingest removes {removed}"
        if slug in disk:
            return f"write [[{slug}]]" if check != "broken_links" or name == slug else f"write [[{slug}|{name}]]"
        return "write the name as plain text" if check == "broken_links" else "remove the entry"
    if check == "orphans":
        return "link it from a page in this ingest"
    if check == "asymmetric_contradictions":
        other = disk.get(item[1], {}).get("path")
        if other and other not in paths:
            return f"run fm_edit.py --contradicts if needed, and add {other} to --paths"
        return "run fm_edit.py --contradicts (it writes both sides)"
    if check == "claim_id_issues":
        return "make the anchor unique on its page, lowercase letters, digits and hyphens only"
    return "correct the sources: path"


def rollback(wiki: Path, paths: list) -> None:
    """Copy `paths` to a temp folder, then restore them to HEAD (pages HEAD lacks are removed)."""
    saved = Path(tempfile.mkdtemp(prefix="wiki-ingest-rollback-"))
    on_disk = [p for p in paths if (wiki / p).is_file()]
    for p in on_disk:
        (saved / p).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(wiki / p, saved / p)
    print(f"Copies of the {len(on_disk)} listed pages: {saved}")
    in_head = [p for p in paths if head_text(wiki, p) is not None]
    if in_head:
        git(wiki, "restore", "--source=HEAD", "--staged", "--worktree", "--", *in_head)
    new = [p for p in paths if p not in in_head]
    if new:
        git(wiki, "rm", "--cached", "--quiet", "--force", "--ignore-unmatch", "--", *new)
        for p in new:
            (wiki / p).unlink()
    print(f"Rolled back: {len(in_head)} pages restored to HEAD, {len(new)} new pages removed")
    rest = unlisted_dirty(wiki, paths)
    if rest:
        print(f"Other uncommitted pages, left as they are: {', '.join(rest)}")


def slugs(paths: list) -> str:
    return ", ".join(Path(p).stem for p in paths)


def main(argv: list) -> int:
    ap = argparse.ArgumentParser(description="Index + commit + log + backfills + mechanical lint for one ingest.")
    ap.add_argument("wiki", help="Path to the wiki root")
    ap.add_argument("--source", required=True, help="Raw vault file, project-relative (vault/...) or absolute")
    ap.add_argument("--title", required=True, help="Source title (commit subject and log entry)")
    ap.add_argument("--paths", nargs="+", required=True,
                    help="Every page written this ingest (WRITE_LIST), wiki-relative; commas also accepted. "
                         "For a rename, list both the old and the new path")
    ap.add_argument("--contradictions", type=int, default=0, help="Contradictions recorded (plan + late-found)")
    ap.add_argument("--verify-decision", action="append", default=[], metavar="SLUG=Y|P|N")
    ap.add_argument("--contradiction-outcome", action="append", default=[], metavar="A|B=OUTCOME")
    ap.add_argument("--trailer", action="append", default=[], help="Commit trailer line, e.g. Co-Authored-By")
    gate = ap.add_mutually_exclusive_group()
    gate.add_argument("--rollback", action="store_true",
                      help="If the structural gate fails, restore the listed pages to HEAD (copies are kept)")
    gate.add_argument("--allow-structural", action="store_true",
                      help="Commit without the structural gate (only when the user accepted the issues)")
    ap.add_argument("--auto", action="store_true",
                    help="The dispatch said `Approval: auto`: mark the commit and the log entry")
    ap.add_argument("--no-lint", action="store_true", help="Skip the mechanical lint (tests, dry runs)")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # cp1252 consoles
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    wiki = Path(a.wiki).resolve()
    if not (wiki / "CLAUDE.md").is_file() and not (wiki / "AGENTS.md").is_file():
        print(f"error: {wiki} does not look like a wiki root", file=sys.stderr)
        return 1

    # ---- pre-commit: validate, index, classify, stage, commit (any failure = nothing committed)
    try:
        paths = normalize_paths(wiki, a.paths)
        verify = parse_pairs(a.verify_decision, VERIFY_DECISIONS, "--verify-decision")
        contra = [("|".join(sorted(s.strip() for s in k.split("|"))), v)  # log pair_keys are sorted
                  for k, v in parse_pairs(a.contradiction_outcome, CONTRA_OUTCOMES, "--contradiction-outcome")]
        src = source_abspath(wiki, a.source)

        has_head = run(["git", "-C", str(wiki), "rev-parse", "--verify", "--quiet", "HEAD"]).returncode == 0
        if a.allow_structural or not has_head:
            gate_status = "skipped (--allow-structural)" if a.allow_structural else "skipped (no commit to compare with)"
        else:
            found, disk = structural_regressions(wiki, paths)
            if found:
                print("ingest_commit: STRUCTURAL GATE FAILED — this ingest adds:")
                for check, items in found.items():
                    for item in items:
                        print(f"- {check}: {' -> '.join(item)}. Fix: {fix_hint(check, item, paths, disk)}")
                if a.rollback:
                    rollback(wiki, paths)
                print("Nothing committed.")
                return 4
            gate_status = "ok"

        r = script("update_index.py", str(wiki))
        if r.returncode != 0:
            raise RuntimeError(f"update_index.py exited {r.returncode}: {(r.stderr or r.stdout).strip()[:300]}")

        removed = [p for p in paths if not (wiki / p).is_file()]
        # HEAD, not the index: after `git mv` the new name is already in the index
        created = [p for p in paths if p not in removed and head_text(wiki, p) is None]
        updated = [p for p in paths if p not in removed and p not in created]

        index_paths = [p for p in INDEX_OUTPUTS if (wiki / p).exists()]
        stage = paths + index_paths + [str(src)]
        git(wiki, "add", "--", *(p for p in stage if p not in removed))
        if removed:  # `git add` refuses a path that `git mv` already took out of the index
            git(wiki, "rm", "--cached", "--quiet", "--ignore-unmatch", "--", *removed)
        if not git(wiki, "diff", "--cached", "--name-only", "--", *stage).strip():
            raise RuntimeError("nothing to commit: the listed pages have no changes")

        body = []
        if created:
            body += ["-m", f"- Created: {slugs(created)}"]
        if updated:
            body += ["-m", f"- Updated: {slugs(updated)}"]
        if removed:
            body += ["-m", f"- Removed: {slugs(removed)}"]
        if a.auto:
            body += ["-m", f"- {AUTO_MARK}"]
        if a.trailer:
            body += ["-m", "\n".join(t.strip() for t in a.trailer if t.strip())]
        git(wiki, "commit", "-m", f"ingest: {a.title}", *body, "--", *stage)
        commit = git(wiki, "rev-parse", "--short", "HEAD").strip()
    except (InputError, RuntimeError) as e:
        print(f"ingest_commit: FAILED before commit — {e}\nNothing committed.", file=sys.stderr)
        return 1

    # ---- post-commit: log, backfills, lint (failures reported, never undo the commit)
    status = [f"Structural gate: {gate_status}"]
    failed = False
    notes = ([f"Removed: {slugs(removed)}"] if removed else []) + ([AUTO_MARK] if a.auto else [])
    r = script("append_log.py", "ingest", "--title", a.title,
               "--created", ",".join(Path(p).stem for p in created),
               "--updated", ",".join(Path(p).stem for p in updated),
               "--contradictions", str(a.contradictions), "--commit", commit, "--wiki", str(wiki),
               *(["--note", "; ".join(notes)] if notes else []))
    if r.returncode == 0:
        status.append("Log: appended")
    else:
        failed = True
        status.append(f"Log: ERROR {(r.stderr or r.stdout).strip()[:200]}")

    for slug, decision in verify:
        r = script("append_corroborate_log.py", "--wiki", str(wiki), "--backfill-ingest",
                   "--page-slug", slug, "--decision", decision)
        out = (r.stdout or r.stderr).strip().splitlines()
        if r.returncode == 0:
            note = "skipped (no corroborate_log row)" if out and out[-1].startswith("skipped") else "stamped"
            status.append(f"Verify-clearing: {slug} — {decision} ({note})")
        else:
            failed = True
            status.append(f"Verify-clearing: {slug} — {decision} (ERROR: {' '.join(out)[:200]})")

    for pair, outcome in contra:
        r = script("append_contradiction_log.py", "--wiki", str(wiki), "--backfill-ingest",
                   "--pair-key", pair, "--outcome", outcome)
        out = (r.stdout or r.stderr).strip().splitlines()
        if r.returncode == 0:
            status.append(f"Contradiction-resolution: {pair} — {outcome} (stamped)")
        else:
            # No matching row is the normal case for an edge the ingest merely touched.
            status.append(f"Contradiction-resolution: {pair} — {outcome} (not stamped: {' '.join(out)[:200]})")

    lint_out = ""
    if a.no_lint:
        status.append("Lint: skipped (--no-lint)")
    else:
        r = script("lint_wiki.py", str(wiki), "--log-mechanical", "--commit", commit)
        lint_out = r.stdout.strip()
        if r.returncode != 0 or not lint_out:
            failed = True
            status.append(f"Lint: ERROR exit {r.returncode}: {r.stderr.strip()[:200]}")
        else:
            status.append("Lint: row logged")

    print(f"ingest_commit: {'PARTIAL' if failed else 'ok'}")
    print(f"Commit: {commit}")
    print(f"Created: {slugs(created) or 'none'}")
    print(f"Updated: {slugs(updated) or 'none'}")
    if removed:
        print(f"Removed: {slugs(removed)}")
    for line in status:
        print(line)
    if lint_out:
        print("\n--- mechanical lint ---")
        print(lint_out)
    return 3 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
