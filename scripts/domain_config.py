#!/usr/bin/env python3
"""Per-wiki domain profile: resolve, inspect and amend.

A wiki declares its domain in `<wiki>/.meta/domain-config.json`:

    {
      "domain": {"slug": "ai-tech", "description": "..."},
      "base": "ai-tech",
      "person_category": "ai-practitioners",          # optional override
      "classifier": {
        "add":    {"credibility_tier_1": ["example.org"], "auth_required": []},
        "remove": {"credibility_tier_3": ["example.net"]}
      }
    }

`base` names a shipped profile in `<plugin>/profiles/<base>.json` (`generic`,
`ai-tech`). The effective profile is the base with the wiki's `add` entries
appended and its `remove` entries dropped, per list key. A wiki with no
domain-config.json resolves to the `generic` base. Plugin updates refresh the
base lists; a wiki's own decisions live only in its domain-config.json, so they
survive updates (before s152 /wiki-capture wrote them into the plugin folder).

List keys: head_preserving, auth_required, credibility_tier_1..3,
credibility_denylist (host patterns), promo_patterns (regexes, read by
pre_screen.py). Entry shapes are documented in the profiles' `_doc`.

Wiki discovery when no root is passed: $WIKI_FORGE_WIKI, then ./wiki, then the
current directory, each accepted only if it holds a CLAUDE.md (a wiki root).

CLI (stdlib only; one JSON object on stdout):
    python domain_config.py show   [--wiki wiki]           # effective profile
    python domain_config.py add    --wiki wiki KEY ENTRY   # record a confirmed addition
    python domain_config.py remove --wiki wiki KEY ENTRY   # drop an entry (base or added)
    python domain_config.py init   --wiki wiki --base ai-tech [--slug S --description D]
                                   [--person-category C] [--trust HOST ...]
                                   [--force [--keep-classifier]]
    python domain_config.py profiles                        # list shipped profiles
    python domain_config.py templates --wiki wiki --base ai-tech   # install schema files

`templates` copies the /wiki-init schema files into a new wiki root: the
profile's override from `skills/wiki-init/templates/profiles/<base>/` when one
exists, else the shared, domain-neutral template. It refuses to overwrite.

Exit codes: 0 ok, 1 no-op (entry already present/absent), 2 usage/config error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
PROFILES_DIR = PLUGIN_ROOT / "profiles"
DEFAULT_BASE = "generic"
CONFIG_REL = Path(".meta") / "domain-config.json"
TEMPLATES_DIR = PLUGIN_ROOT / "skills" / "wiki-init" / "templates"
SCHEMA_FILES = ("CLAUDE.md", "AGENTS.md", "README.md", "WORKFLOWS.md",
                "CATEGORIES.md", "SCHEMA_CHANGELOG.md")
LIST_KEYS = (
    "head_preserving",
    "auth_required",
    "credibility_tier_1",
    "credibility_tier_2",
    "credibility_tier_3",
    "credibility_denylist",
    "promo_patterns",
)


class DomainConfigError(ValueError):
    pass


def find_wiki_root(start: Path | None = None) -> Path | None:
    """Best-effort wiki root: $WIKI_FORGE_WIKI, ./wiki, then cwd (needs CLAUDE.md)."""
    cands = []
    env = os.environ.get("WIKI_FORGE_WIKI")
    if env:
        cands.append(Path(env))
    base = start or Path.cwd()
    cands += [base / "wiki", base]
    for c in cands:
        if (c / "CLAUDE.md").is_file():
            return c.resolve()
    return None


def config_path(wiki_root: Path) -> Path:
    return Path(wiki_root) / CONFIG_REL


def shipped_profiles() -> list[str]:
    return sorted(p.stem for p in PROFILES_DIR.glob("*.json"))


def load_profile(name: str) -> dict:
    p = PROFILES_DIR / f"{name}.json"
    if not p.is_file():
        raise DomainConfigError(
            f"unknown base profile {name!r}; shipped: {', '.join(shipped_profiles())}")
    return json.loads(p.read_text(encoding="utf-8"))


def read_wiki_config(wiki_root: Path | None) -> dict:
    """The raw per-wiki config, or {} when absent. Raises on malformed JSON."""
    if wiki_root is None:
        return {}
    p = config_path(wiki_root)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise DomainConfigError(f"{p}: invalid JSON ({e})") from e
    if not isinstance(data, dict):
        raise DomainConfigError(f"{p}: top level must be an object")
    return data


def _merge(base: list, add: list, remove: list) -> list:
    drop = set(remove)
    out, seen = [], set()
    for e in list(base) + list(add):
        if e in drop or e in seen:
            continue
        seen.add(e)
        out.append(e)
    return out


def resolve(wiki_root: Path | None = None, *, discover: bool = True) -> dict:
    """Effective profile for a wiki: base profile + the wiki's add/remove layers.

    Returns {"base", "domain", "person_category", "config_path", "configured",
    and every LIST_KEYS list}.
    """
    if wiki_root is None and discover:
        wiki_root = find_wiki_root()
    cfg = read_wiki_config(wiki_root)
    base_name = cfg.get("base", DEFAULT_BASE)
    prof = load_profile(base_name)
    cls = cfg.get("classifier") or {}
    add, rem = cls.get("add") or {}, cls.get("remove") or {}
    for k in list(add) + list(rem):
        if k not in LIST_KEYS:
            raise DomainConfigError(f"unknown classifier key {k!r}; valid: {', '.join(LIST_KEYS)}")
    out = {
        "base": base_name,
        "domain": cfg.get("domain") or {"slug": prof.get("profile", base_name),
                                        "description": prof.get("description", "")},
        "person_category": cfg.get("person_category") or prof.get("person_category", "people"),
        "config_path": str(config_path(wiki_root)) if wiki_root else None,
        "configured": bool(cfg),
    }
    for k in LIST_KEYS:
        out[k] = _merge(prof.get(k, []), add.get(k, []), rem.get(k, []))
    return out


def _write(wiki_root: Path, cfg: dict) -> None:
    p = config_path(wiki_root)
    p.parent.mkdir(parents=True, exist_ok=True)
    # open(), not write_text(newline=...): that keyword needs Python 3.10.
    with p.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")


def _layer(cfg: dict, which: str, key: str) -> list:
    return cfg.setdefault("classifier", {}).setdefault(which, {}).setdefault(key, [])


def _prune(cfg: dict) -> None:
    cls = cfg.get("classifier", {})
    for which in ("add", "remove"):
        layer = cls.get(which, {})
        for k in [k for k, v in layer.items() if not v]:
            del layer[k]


def amend(wiki_root: Path, op: str, key: str, entry: str) -> bool:
    """Add or remove one classifier entry in the wiki's layer. Returns False on no-op."""
    if key not in LIST_KEYS:
        raise DomainConfigError(f"unknown classifier key {key!r}; valid: {', '.join(LIST_KEYS)}")
    entry = entry.strip()
    if not entry:
        raise DomainConfigError("empty entry")
    if key == "promo_patterns":
        try:
            re.compile(entry)
        except re.error as e:
            raise DomainConfigError(f"invalid regex {entry!r}: {e}") from None
    if not config_path(wiki_root).is_file():
        raise DomainConfigError(
            f"{config_path(wiki_root)} missing; run `domain_config.py init --wiki {wiki_root} --base <profile>` first")
    cfg = read_wiki_config(wiki_root)
    effective = resolve(wiki_root, discover=False)[key]
    add, rem = _layer(cfg, "add", key), _layer(cfg, "remove", key)
    if op == "add":
        if entry in effective:
            return False
        if entry in rem:
            rem.remove(entry)          # un-remove a base entry
        if entry not in load_profile(cfg.get("base", DEFAULT_BASE)).get(key, []):
            add.append(entry)
    else:
        if entry not in effective:
            return False
        if entry in add:
            add.remove(entry)
        if entry in load_profile(cfg.get("base", DEFAULT_BASE)).get(key, []):
            rem.append(entry)
    _prune(cfg)
    _write(wiki_root, cfg)
    return True


_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def normalize_host(entry: str) -> str:
    """`https://www.Journal.org/path/` -> `journal.org/path`; keeps `*.tld` and path prefixes."""
    e = entry.strip().lower()
    e = re.sub(r"^[a-z][a-z0-9+.-]*://", "", e)
    if e.startswith("www."):
        e = e[4:]
    return e.rstrip("/")


def init(wiki_root: Path, base: str, slug: str | None, description: str | None, force: bool,
         person_category: str | None = None, trust: list[str] | None = None,
         keep_classifier: bool = False) -> dict:
    """Write a fresh domain-config.json. `trust` hosts seed the credibility_tier_1
    add layer (entries already in the base are skipped); `person_category` is
    recorded when given (it must be a kebab-case slug). With `force` +
    `keep_classifier` (/wiki-init --reconfigure), the existing add/remove layers
    are carried over, so a wiki's confirmed decisions survive a base change."""
    prof = load_profile(base)
    p = config_path(wiki_root)
    if p.is_file() and not force:
        raise DomainConfigError(f"{p} exists; pass --force to overwrite")
    if keep_classifier and not force:
        raise DomainConfigError("--keep-classifier only applies with --force")
    old_cls = (read_wiki_config(wiki_root).get("classifier") or {}) if keep_classifier else {}
    if slug is not None and not _SLUG_RE.match(slug):
        raise DomainConfigError(f"domain slug must be kebab-case: {slug!r}")
    cfg = {
        "domain": {"slug": slug or prof.get("profile", base),
                   "description": description or prof.get("description", "")},
        "base": base,
    }
    if person_category is not None:
        pc = person_category.strip()
        if not _SLUG_RE.match(pc):
            raise DomainConfigError(f"person category must be a kebab-case slug: {person_category!r}")
        cfg["person_category"] = pc
    layers = {w: {k: list(v) for k, v in (old_cls.get(w) or {}).items()} for w in ("add", "remove")}
    add = layers["add"].setdefault("credibility_tier_1", [])
    in_base = set(prof.get("credibility_tier_1", []))
    for raw in trust or []:
        host = normalize_host(raw)
        if not host or " " in host:
            raise DomainConfigError(f"not a host or host/path: {raw!r}")
        if host not in in_base and host not in add:
            add.append(host)
    cfg["classifier"] = layers
    _prune(cfg)
    _write(wiki_root, cfg)
    return cfg


def template_sources(base: str) -> dict[str, Path]:
    """Schema file name -> the template /wiki-init installs for `base`."""
    load_profile(base)  # validates the name
    out = {}
    for name in SCHEMA_FILES:
        override = TEMPLATES_DIR / "profiles" / base / name
        out[name] = override if override.is_file() else TEMPLATES_DIR / name
    return out


def install_templates(wiki_root: Path, base: str, today: str | None = None) -> dict:
    """Copy the schema files for `base` into a new wiki root. Never overwrites."""
    if not wiki_root.is_dir():
        raise DomainConfigError(f"wiki root does not exist: {wiki_root}")
    sources = template_sources(base)
    clash = [n for n in sources if (wiki_root / n).exists()]
    if clash:
        raise DomainConfigError(f"refusing to overwrite: {', '.join(clash)} already in {wiki_root}")
    today = today or date.today().isoformat()
    for name, src in sources.items():
        data = src.read_bytes()
        if name == "SCHEMA_CHANGELOG.md":
            data = data.replace(b"<DATE>", today.encode())
        (wiki_root / name).write_bytes(data)
    return {name: src.relative_to(TEMPLATES_DIR).as_posix() for name, src in sources.items()}


def _wiki_arg(value: str | None) -> Path:
    root = Path(value).resolve() if value else find_wiki_root()
    if root is None or not (root / "CLAUDE.md").is_file():
        raise DomainConfigError(f"not a wiki root (no CLAUDE.md): {value or Path.cwd()}")
    return root


def main(argv: list[str] | None = None) -> int:
    # Profiles hold non-ASCII (currency symbols in promo_patterns); a cp1252
    # Windows console would crash on them.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show")
    s.add_argument("--wiki")
    for name in ("add", "remove"):
        s = sub.add_parser(name)
        s.add_argument("--wiki")
        s.add_argument("key", choices=LIST_KEYS)
        s.add_argument("entry")
    s = sub.add_parser("init")
    s.add_argument("--wiki")
    s.add_argument("--base", required=True)
    s.add_argument("--slug")
    s.add_argument("--description")
    s.add_argument("--person-category")
    s.add_argument("--trust", action="append", default=[], metavar="HOST",
                   help="seed a trusted host into credibility_tier_1 (repeatable)")
    s.add_argument("--force", action="store_true")
    s.add_argument("--keep-classifier", action="store_true",
                   help="with --force: carry over the existing add/remove layers")
    sub.add_parser("profiles")
    s = sub.add_parser("templates")
    s.add_argument("--wiki", required=True)
    s.add_argument("--base", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "profiles":
            print(json.dumps({"profiles": shipped_profiles()}))
            return 0
        if a.cmd == "templates":
            root = Path(a.wiki).resolve()
            print(json.dumps({"wiki": str(root), "base": a.base,
                              "installed": install_templates(root, a.base)}))
            return 0
        root = _wiki_arg(a.wiki)
        if a.cmd == "show":
            print(json.dumps(resolve(root, discover=False), indent=2, ensure_ascii=False))
            return 0
        if a.cmd == "init":
            print(json.dumps({"written": str(config_path(root)),
                              "config": init(root, a.base, a.slug, a.description, a.force,
                                             person_category=a.person_category,
                                             trust=a.trust,
                                             keep_classifier=a.keep_classifier)}))
            return 0
        changed = amend(root, a.cmd, a.key, a.entry)
        print(json.dumps({"changed": changed, "op": a.cmd, "key": a.key, "entry": a.entry,
                          "config": str(config_path(root))}))
        return 0 if changed else 1
    except DomainConfigError as e:
        print(json.dumps({"error": str(e)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
