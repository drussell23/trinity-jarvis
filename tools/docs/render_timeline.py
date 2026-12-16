#!/usr/bin/env python3
"""render_timeline - docs/JARVIS_vs_INDUSTRY_TIMELINE.md from its facts.

The page used to be typed by hand, and its industry dates drifted a year
wrong ("Claude has no computer use" in August 2025; computer use shipped on
2024-10-22). Now every fact lives in ``docs/data/industry_timeline.yaml``,
each company entry carries its source's own words, and commit counts and the
start date come from git (``docs/data/timeline_git_facts.json``).

    render_timeline.py                write the page (after validating)
    render_timeline.py --check        exit 1 on any broken rule or a stale page
    render_timeline.py --refresh-git  re-read counts and the start date from git

``--check`` never runs git for counts, so it gives the same answer on a full
clone, a shallow CI clone and the history-free public snapshot.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "docs" / "data" / "industry_timeline.yaml"
FACTS = ROOT / "docs" / "data" / "timeline_git_facts.json"
PAGE = ROOT / "docs" / "JARVIS_vs_INDUSTRY_TIMELINE.md"
SCHEMA = "industry_timeline.v1"
_SHA = re.compile(r"[0-9a-f]{7,40}\Z")
_EVENT_KEYS = ("company", "event", "source_url", "source_quote")
_MILESTONE_KEYS = ("title", "repo", "maturity", "how_it_differs")


# ---------------------------------------------------------------- loading

def load_data(path: Path = DATA) -> Dict[str, Any]:
    """The facts file, parsed strictly (a key named twice is refused)."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from backend.core.policy_file import parse_strict

    data = parse_strict(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError(f"{path}: not a {SCHEMA} file")
    return data


def load_facts(path: Path = FACTS) -> Dict[str, Any]:
    """What --refresh-git last read from git ({} before the first refresh)."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


# ---------------------------------------------------------------- the rules

def iso(value: Any) -> Optional[str]:
    """*value* as a YYYY-MM-DD string, or None when it is not a real date."""
    text = value.isoformat() if isinstance(value, date) else str(value or "")
    try:
        return date.fromisoformat(text).isoformat() if len(text) == 10 else None
    except ValueError:
        return None


def _missing(row: Dict[str, Any], keys: tuple, where: str) -> List[str]:
    return [f"{where}: no {key}" for key in keys if not str(row.get(key) or "").strip()]


def event_errors(row: Dict[str, Any], where: str) -> List[str]:
    """An industry entry: real dates, an https source and the source's words."""
    errors = _missing(row, _EVENT_KEYS, where)
    for key in ("date", "verified_on"):
        if iso(row.get(key)) is None:
            errors.append(f"{where}: {key} is not an ISO date")
    if not str(row.get("source_url") or "").startswith("https://"):
        errors.append(f"{where}: source_url is not https")
    happened, read = iso(row.get("date")), iso(row.get("verified_on"))
    if happened and read and read < happened:
        errors.append(f"{where}: verified before it happened")
    return errors


def milestone_errors(row: Dict[str, Any], where: str, policy: Dict[str, Any]) -> List[str]:
    """A Trinity entry: a date, a known repo and label, evidence, a real sha."""
    errors = _missing(row, _MILESTONE_KEYS, where)
    if iso(row.get("date")) is None:
        errors.append(f"{where}: date is not an ISO date")
    if row.get("repo") not in {r["name"] for r in policy["repos"]}:
        errors.append(f"{where}: unknown repo {row.get('repo')!r}")
    if row.get("maturity") not in policy["maturity"]:
        errors.append(f"{where}: unknown maturity {row.get('maturity')!r}")
    if not row.get("evidence_paths"):
        errors.append(f"{where}: no evidence_paths")
    sha = row.get("commit_sha")
    if sha is not None and not _SHA.match(str(sha)):
        errors.append(f"{where}: commit_sha {sha!r} is not a hex sha")
    if row.get("maturity") in ("shipped_on_main", "benchmarked") and sha is None:
        errors.append(f"{where}: {row.get('maturity')} needs a commit_sha")
    return errors


def _strings(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)
    elif isinstance(node, str):
        yield node


def banned_errors(data: Dict[str, Any]) -> List[str]:
    """Any entry using a phrase the policy bans (its own list is exempt)."""
    patterns = [re.compile(p, re.IGNORECASE) for p in data["policy"]["banned_patterns"]]
    rows = {"events": data.get("industry_events"), "milestones": data.get("trinity_milestones")}
    texts = [data.get("title"), data.get("intro"), *_strings(rows)]
    return [f"banned phrase {p.pattern!r} in: {t[:80]}"
            for t in texts if isinstance(t, str) for p in patterns if p.search(t)]


def order_errors(rows: List[Dict[str, Any]], name: str) -> List[str]:
    """Entries kept in date order, so the file reads as a timeline too."""
    dates = [iso(r.get("date")) or "" for r in rows]
    return [] if dates == sorted(dates) else [f"{name}: not in date order"]


def errors(data: Dict[str, Any]) -> List[str]:
    """Every broken rule in the facts file (empty when it is sound)."""
    policy = data.get("policy") or {}
    if not all(k in policy for k in ("repos", "maturity", "banned_patterns")):
        return ["policy: needs repos, maturity and banned_patterns"]
    events = data.get("industry_events") or []
    milestones = data.get("trinity_milestones") or []
    out = [] if events and milestones else ["no industry_events or no trinity_milestones"]
    for i, row in enumerate(events):
        out += event_errors(row, f"industry_events[{i}]")
    for i, row in enumerate(milestones):
        out += milestone_errors(row, f"trinity_milestones[{i}]", policy)
    out += order_errors(events, "industry_events") + order_errors(milestones, "trinity_milestones")
    return out + banned_errors(data)


# ---------------------------------------------------------------- git

def git(repo: Path, *args: str) -> Optional[str]:
    """git's output in *repo*, or None when git or the repo cannot answer."""
    try:
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                              text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def repo_root(name: str) -> Optional[Path]:
    """This checkout for ``jarvis``; a sibling only where it is present."""
    if name == "jarvis":
        return ROOT
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from backend.core.trinity_repos import repo_path

    return repo_path(name)


def full_history(repo: Path) -> bool:
    """A clone whose history can be trusted for counts and ancestry."""
    return git(repo, "rev-parse", "--is-shallow-repository") == "false"


def read_repo(name: str) -> Optional[Dict[str, Any]]:
    """Commit count and first commit of one repo, or None when unreadable."""
    root = repo_root(name)
    if root is None or not full_history(root):
        return None
    count = git(root, "rev-list", "--count", "HEAD")
    first = git(root, "log", "--max-parents=0", "--format=%ad %h", "--date=short", "HEAD")
    if not count or not first:
        return None
    start, sha = sorted(first.splitlines())[0].split()
    return {"commits": int(count), "first_commit": sha, "first_date": start}


def refresh_facts(data: Dict[str, Any], old: Dict[str, Any]) -> Dict[str, Any]:
    """Facts re-read from git; a repo that cannot be read keeps its old entry."""
    repos, kept = {}, []
    for entry in data["policy"]["repos"]:
        fresh = read_repo(entry["name"])
        if fresh is None and entry["name"] in old.get("repos", {}):
            kept.append(entry["name"])
        repos[entry["name"]] = fresh or old.get("repos", {}).get(entry["name"])
    as_of = git(ROOT, "log", "-1", "--format=%ad", "--date=short", "HEAD") or old.get("as_of")
    return {"as_of": as_of, "repos": {k: v for k, v in repos.items() if v}, "kept": sorted(kept)}


# ---------------------------------------------------------------- render

def _cell(text: Any) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def header(data: Dict[str, Any], facts: Dict[str, Any]) -> List[str]:
    """Title, intro, and the git facts line."""
    titles = {r["name"]: r["title"] for r in data["policy"]["repos"]}
    repos = facts.get("repos", {})
    counts = " · ".join(f"{titles[n]} {repos[n]['commits']:,}" for n in titles if n in repos)
    jarvis = repos.get("jarvis", {})
    lines = [f"# {data['title']}", "",
             "*Generated by `tools/docs/render_timeline.py` from `docs/data/industry_timeline.yaml`."
             " Edit the data file, not this page.*", "", _cell(data["intro"]), ""]
    if jarvis:
        lines += [f"**First commit:** {jarvis['first_date']} (`{jarvis['first_commit']}`). "
                  f"**Commits as of {facts.get('as_of')}:** {counts}.", ""]
    return lines


def before_start(data: Dict[str, Any], facts: Dict[str, Any]) -> List[str]:
    """The industry entries that came before JARVIS's first commit."""
    start = facts.get("repos", {}).get("jarvis", {}).get("first_date")
    if not start:
        return []
    earlier = [f"{e['company']}: {_cell(e['event'])} ({iso(e['date'])})"
               for e in data["industry_events"] if iso(e["date"]) < start]
    return ["**Already shipped before the first commit:** " + "; ".join(earlier) + ".", ""] if earlier else []


def _row(r: Dict[str, Any], titles: Dict[str, str], n: int) -> tuple:
    if "company" in r:
        return iso(r["date"]), r["company"], _cell(r["event"]), f"[source {n}](#source-{n})"
    sha = f" · `{r['commit_sha']}`" if r.get("commit_sha") else ""
    return iso(r["date"]), titles[r["repo"]], _cell(r["title"]), f"`{r['maturity']}`{sha}"


def table(data: Dict[str, Any]) -> List[str]:
    """One chronological table of both kinds of entry."""
    titles = {r["name"]: r["title"] for r in data["policy"]["repos"]}
    numbered = [(r, i + 1) for i, r in enumerate(data["industry_events"])]
    rows = [_row(r, titles, n) for r, n in numbered]
    rows += [_row(r, titles, 0) for r in data["trinity_milestones"]]
    rows.sort(key=lambda row: (row[0], row[1] not in titles.values()))
    lines = ["## The timeline", "", "| Date | Who | What | Source or status |",
             "|---|---|---|---|"]
    return lines + [f"| {d} | {who} | {what} | {how} |" for d, who, what, how in rows] + [""]


def labels(data: Dict[str, Any]) -> List[str]:
    """What each maturity label means."""
    lines = ["## Status labels", "", "| Label | Meaning |", "|---|---|"]
    return lines + [f"| `{k}` | {_cell(v)} |" for k, v in data["policy"]["maturity"].items()] + [""]


def differs(data: Dict[str, Any]) -> List[str]:
    """How each Trinity entry differs, with its evidence."""
    lines = ["## How JARVIS differs", ""]
    for r in data["trinity_milestones"]:
        files = ", ".join(f"`{p}`" for p in r["evidence_paths"])
        lines += [f"- **{_cell(r['title'])}** ({iso(r['date'])}, `{r['maturity']}`). "
                  f"{_cell(r['how_it_differs'])} Evidence: {files}."]
    return lines + [""]


def sources(data: Dict[str, Any]) -> List[str]:
    """Each industry entry's source, in its own words."""
    lines = ["## Sources", ""]
    for n, e in enumerate(data["industry_events"], 1):
        lines += [f'<a id="source-{n}"></a>{n}. {e["company"]}, {iso(e["date"])}: '
                  f'"{_cell(e["source_quote"])}" {e["source_url"]} (read {iso(e["verified_on"])})']
    return lines + [""]


def render(data: Dict[str, Any], facts: Dict[str, Any]) -> str:
    """The whole page, as text."""
    parts: List[Callable[..., List[str]]] = [header, before_start]
    lines = [line for part in parts for line in part(data, facts)]
    for part in (table, labels, differs, sources):
        lines += part(data)
    return "\n".join(lines).rstrip("\n") + "\n"


# ---------------------------------------------------------------- command line

def check(data: Dict[str, Any], facts: Dict[str, Any], page: Path = PAGE) -> List[str]:
    """Broken rules, plus a page that no longer matches its facts."""
    problems = errors(data)
    current = page.read_text(encoding="utf-8") if page.exists() else ""
    if not problems and current != render(data, facts):
        problems.append(f"{page.name} is stale: run tools/docs/render_timeline.py")
    return problems


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--refresh-git", action="store_true")
    args = parser.parse_args(argv)
    data, facts = load_data(), load_facts()
    if args.refresh_git:
        facts = refresh_facts(data, facts)
        FACTS.write_text(json.dumps(facts, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"git facts as of {facts['as_of']}; kept from before: {facts['kept'] or 'none'}")
    problems = check(data, facts, PAGE) if args.check else errors(data)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems or args.check:
        return 1 if problems else 0
    PAGE.write_text(render(data, facts), encoding="utf-8")
    print(f"wrote {PAGE.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
