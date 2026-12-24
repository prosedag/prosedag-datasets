"""Write data/<id>/changes.jsonl: real changes that touched several documents of a set.

    python tools/find_changes.py [<id> ...]

Run tools/build.py first. These are candidates for an answer key and nobody has read them.
Changed together does not mean that one depends on the other.

- git sources: a commit since 2025 that changes 2 to 6 of the documents and adds at least
  6 words that the old text of that place did not have, in 2 or more of them.
- eCFR sources: the sections of the set whose words changed on the same day, 2 or more, since
  2017. One day can hold more than one rule. This downloads many old versions, slowly.
"""
import datetime
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from build import CACHE, DROPPED, ROOT, catalogue, clone, ecfr, fetch, git, selected

SINCE = "2025-01-01"
NEW_WORDS = 6
ECFR_START = "2017-01-03"  # what eCFR lists up to here is the start of its record, not a change


def new_words(repo: Path, commit: str, names: list[str]) -> dict[str, int]:
    diff = subprocess.run(["git", "-C", str(repo), "show", "--no-renames", "--format=", "-U0", commit, "--", *names],
                          capture_output=True, text=True, errors="replace", check=True).stdout
    counts = {}
    for part in diff.split("diff --git ")[1:]:
        name = part.split("\n", 1)[0].split(" b/", 1)[1]
        added, removed = set(), set()
        for line in part.split("\n"):
            if line.startswith("+") and not line.startswith("+++ "):
                added.update(line[1:].split())
            elif line.startswith("-") and not line.startswith("--- "):
                removed.update(line[1:].split())
        counts[name] = len(added - removed)
    return counts


def git_changes(source: dict[str, Any]) -> list[dict[str, Any]]:
    found = []
    for part in source["repos"]:
        repo = clone(part["repo"])
        docs = set(selected(repo, part["commit"], part))
        log = git(repo, "log", "--no-merges", "--no-renames", "--diff-filter=M", f"--since={SINCE}",
                  "--name-only", "--format=@@%H|%cs|%s", part["commit"])
        rows = []
        for entry in log.split("@@")[1:]:
            head, *names = entry.strip().split("\n")
            names = [n for n in names if n in docs]
            if 2 <= len(names) <= 6:
                rows.append((*head.split("|", 2), names))
        with ThreadPoolExecutor(6) as pool:
            counts = list(pool.map(new_words, [repo] * len(rows), [r[0] for r in rows], [r[3] for r in rows]))
        for (commit, date, subject, _), count in zip(rows, counts, strict=True):
            real = sorted(n for n, c in count.items() if c >= NEW_WORDS)
            if len(real) >= 2:
                found.append({"date": date, "repo": part["repo"], "commit": commit, "subject": subject,
                              "documents": real})
    return found


def section_texts(path: Path) -> dict[str, str]:
    """Each section and appendix with its words, without the editorial parts."""
    def words(node: ET.Element) -> str:
        return (node.text or "") + "".join(
            ("" if child.tag in DROPPED else words(child)) + (child.tail or "") for child in node)
    return {node.get("N", ""): "".join(words(node).split())
            for node in ET.parse(path).getroot().iter() if node.tag in ("DIV8", "DIV9")}


def listed_changes(source: dict[str, Any], part: dict[str, Any]) -> dict[str, set[str]]:
    """The sections that eCFR lists for each day. On the day a rule is published, it lists a
    section although only a note about the coming change is new."""
    url = f"https://www.ecfr.gov/api/versioner/v1/versions/title-{part['title']}.json?part={part['part']}"
    listing = fetch(url, CACHE / "ecfr" / f"versions_{source['date']}_{part['title']}_{part['part']}.json")
    sections, subparts = set(part.get("sections", [])), set(part.get("subparts", []))
    days: dict[str, set[str]] = {}
    for v in json.loads(listing.read_text(encoding="utf-8"))["content_versions"]:
        inside = not sections and not subparts or v["identifier"] in sections or v["subpart"] in subparts
        if inside and v["substantive"] and ECFR_START < v["date"] <= source["date"]:
            days.setdefault(v["date"], set()).add(v["identifier"])
    return days


def text_on(part: dict[str, Any], day: str) -> dict[str, str]:
    queries = [{"part": part["part"], "section": s} for s in part.get("sections", [])]
    queries += [{"part": part["part"], "subpart": s} for s in part.get("subparts", [])]
    texts: dict[str, str] = {}
    for query in queries or [{"part": part["part"]}]:
        texts |= section_texts(ecfr(part["title"], query, day))
    return texts


def ecfr_changes(source: dict[str, Any]) -> list[dict[str, Any]]:
    listed = [(part, listed_changes(source, part)) for part in source["parts"]]
    total: dict[tuple[str, int], int] = {}
    for part, days in listed:
        for day, names in days.items():
            total[day, part["title"]] = total.get((day, part["title"]), 0) + len(names)

    def compare(row: tuple[dict[str, Any], dict[str, set[str]]]) -> list[tuple[str, int, str]]:
        part, days = row
        order, found = sorted(days), []
        for i, day in enumerate(order):
            if total[day, part["title"]] < 2:
                continue
            # Nothing changed between the day listed before this one and the day before it.
            old = text_on(part, order[i - 1] if i else ECFR_START)
            new = text_on(part, day)
            found += [(day, part["title"], n) for n in days[day] if old.get(n) != new.get(n)]
        return found

    changed: dict[tuple[str, int], list[str]] = {}
    with ThreadPoolExecutor(2) as pool:
        for rows in pool.map(compare, listed):
            for day, title, name in rows:
                changed.setdefault((day, title), []).append(name)
    return [{"date": day, "title": title, "sections": sorted(names),
             "version_before": str(datetime.date.fromisoformat(day) - datetime.timedelta(days=1))}
            for (day, title), names in changed.items() if len(names) >= 2]


def main() -> None:
    sources = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
    for source in sources:
        if sys.argv[1:] and source["id"] not in sys.argv[1:]:
            continue
        rows = (ecfr_changes if "date" in source else git_changes)(source)
        rows.sort(key=lambda r: json.dumps(r, sort_keys=True))
        rows.sort(key=lambda r: r["date"], reverse=True)
        text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        target = ROOT / "data" / source["id"] / "changes.jsonl"
        if rows:
            target.write_text(text, encoding="utf-8", newline="\n")
        else:
            target.unlink(missing_ok=True)
        recent = sum(r["date"] >= "2026-10" for r in rows)
        print(f"{source['id']}: {len(rows)} changes, {recent} since 2026-10", flush=True)
    catalogue(sources)


if __name__ == "__main__":
    main()
