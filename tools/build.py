"""Build data/ from sources.json: fetch each source at its fixed version and copy or convert it.

    python tools/build.py                       build every source
    python tools/build.py laravel-docs          build one source
    python tools/build.py hipaa-fda --version 2023-01-03 --out /tmp/before
                                                one source at another date (or commit)

Needs Python 3.10 and git, and no other package. Downloads are kept in .cache/.
"""
import argparse
import fnmatch
import gzip
import hashlib
import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".cache"


# --- git sources: files are copied byte for byte ---

def git(repo: Path, *args: str) -> str:
    run = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return run.stdout


def clone(repo: str) -> Path:
    """A clone of github.com/<repo> without file contents; git fetches those when needed."""
    path = CACHE / "git" / repo.replace("/", "__")
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "-q", "--filter=blob:none", "--no-checkout",
                        f"https://github.com/{repo}", str(path)], check=True)
    return path


def selected(repo: Path, commit: str, part: dict[str, Any]) -> list[str]:
    names = git(repo, "ls-tree", "-r", "--name-only", commit).splitlines()
    return [n for n in names
            if any(fnmatch.fnmatchcase(n, p) for p in part["include"])
            and not any(fnmatch.fnmatchcase(n, p) for p in part.get("exclude", []))]


def build_git(source: dict[str, Any], version: str | None, out: Path) -> None:
    parts = source["repos"]
    if version and len(parts) > 1:
        raise SystemExit(f"{source['id']} has several repositories; --version takes one commit")
    for part in parts:
        repo, commit = clone(part["repo"]), version or part["commit"]
        try:
            git(repo, "cat-file", "-e", f"{commit}^{{commit}}")
        except subprocess.CalledProcessError:
            git(repo, "fetch", "-q", "origin", commit)
        docs = selected(repo, commit, part)
        if not docs:
            raise SystemExit(f"{part['repo']}: no file matches")
        # The checkout is only there to fetch all contents in one go.
        git(repo, "sparse-checkout", "set", "--no-cone", *("/" + n for n in docs + part["licence_files"]))
        git(repo, "checkout", "-q", "--force", "--detach", commit)
        sub = part["repo"].split("/")[1] if len(parts) > 1 else ""
        for folder, names in (("docs", docs), ("licence", part["licence_files"])):
            for name in names:
                target = out / folder / sub / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(blob(repo, commit, name))


def blob(repo: Path, commit: str, name: str) -> bytes:
    """The stored content: a checkout can change the line endings."""
    return subprocess.run(["git", "-C", str(repo), "cat-file", "blob", f"{commit}:{name}"],
                          capture_output=True, check=True).stdout


# --- eCFR sources: XML is converted to Markdown ---

# Editorial parts that are not the text of the rule. CITA names the amendments of a section.
DROPPED = {"AUTH", "SOURCE", "CITA", "XREF", "SECAUTH", "EDNOTE", "APPRO"}
HEADINGS = {"HD1": "###", "HD2": "####", "HD3": "#####"}


def fetch(url: str, target: Path) -> Path:
    if target.exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    for wait in (2, 10, 30, 60, None):
        try:
            request = urllib.request.Request(url, headers={"Accept-Encoding": "gzip"})
            with urllib.request.urlopen(request, timeout=120) as reply:
                body = reply.read()
            if reply.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            part = target.with_suffix(".part")
            part.write_bytes(body)
            part.replace(target)
            time.sleep(1)
            return target
        except urllib.error.HTTPError as error:
            if error.code not in (429, 502, 503, 504) or wait is None:
                raise
            time.sleep(wait)
    raise AssertionError


def ecfr(title: int, query: dict[str, Any], date: str) -> Path:
    text = urllib.parse.urlencode(query)
    name = re.sub(r"[^\w.-]+", "_", f"{date}_title-{title}_{text}") + ".xml"
    return fetch(f"https://www.ecfr.gov/api/versioner/v1/full/{date}/title-{title}.xml?{text}",
                 CACHE / "ecfr" / name)


def escape(text: str) -> str:
    return re.sub(r"([\\*_`<])", r"\\\1", text)


def inline(node: ET.Element) -> str:
    """The words of *node*. Italics are dropped; raised and lowered characters are kept."""
    parts = [escape(node.text or "")]
    for child in node:
        if child.tag in DROPPED:
            pass
        elif child.tag in ("br", "img"):
            parts.append(" [image] " if child.tag == "img" else " ")
        elif child.tag in ("sup", "SU"):
            parts.append(f"<sup>{inline(child).strip()}</sup>")
        elif child.tag == "sub":
            parts.append(f"<sub>{inline(child).strip()}</sub>")
        else:
            parts.append(inline(child))
        parts.append(escape(child.tail or ""))
    return re.sub(r"\s+", " ", "".join(parts))


def paragraph(node: ET.Element) -> str:
    text = inline(node).strip()
    text = re.sub(r"^(\d+)([.)])(?=\s|$)", r"\1\\\2", text)  # not a list
    return re.sub(r"^([#>+=~-])", r"\\\1", text)


def table(node: ET.Element) -> list[str]:
    grid: list[dict[int, str]] = []
    for r, row in enumerate(node.iter("TR")):
        while len(grid) <= r:
            grid.append({})
        column = 0
        for cell in row:
            while column in grid[r]:
                column += 1
            text = inline(cell).strip().replace("|", "\\|")
            for down in range(int(cell.get("rowspan") or 1)):
                while len(grid) <= r + down:
                    grid.append({})
                for right in range(int(cell.get("colspan") or 1)):
                    grid[r + down][column + right] = text if (down, right) == (0, 0) else ""
            column += int(cell.get("colspan") or 1)
    width = max((max(row) + 1 for row in grid if row), default=0)
    lines = ["| " + " | ".join(row.get(c, "") for c in range(width)) + " |" for row in grid if row]
    if lines:
        lines.insert(1, "|" + " --- |" * width)
    blocks = [inline(c).strip() for c in node.iter("CAPTION")]
    return [b for b in blocks if b] + (["\n".join(lines)] if lines else [])


def convert(node: ET.Element, files: dict[str, list[str]], name: str, split: bool) -> None:
    for child in node:
        tag = child.tag
        if tag in DROPPED:
            continue
        if tag == "DIV6" and split:
            convert(child, files, f"{name}-subpart-{child.get('N')}", split)
        elif tag in ("DIV6", "DIV7", "DIV8", "DIV9", "DIV", "EXTRACT", "NOTE", "EXAMPLE", "FTNT"):
            convert(child, files, name, split)
        elif tag == "TABLE":
            files.setdefault(name, []).extend(table(child))
        elif tag == "HEAD":
            level = {"DIV5": "#", "DIV6": "#"}.get(node.tag, "##")
            files.setdefault(name, []).append(f"{level} {inline(child).strip()}")
        elif tag in HEADINGS:
            files.setdefault(name, []).append(f"{HEADINGS[tag]} {inline(child).strip()}")
        elif tag == "img":
            files.setdefault(name, []).append("[image]")
        else:
            text = paragraph(child)
            if text:
                files.setdefault(name, []).append(text)


def build_ecfr(source: dict[str, Any], version: str | None, out: Path) -> None:
    for part in source["parts"]:
        title, number = part["title"], part["part"]
        name = f"title-{title}-part-{number}"
        queries = [({"part": number, "section": s}, f"title-{title}-section-{s}") for s in part.get("sections", [])]
        queries += [({"part": number, "subpart": s}, f"{name}-subpart-{s}") for s in part.get("subparts", [])]
        for query, file_name in queries or [({"part": number}, name)]:
            root = ET.parse(ecfr(title, query, version or source["date"])).getroot()
            files: dict[str, list[str]] = {}
            wrapper = ET.Element("ROOT")
            wrapper.append(root)
            if root.tag == "DIV5":
                convert(root, files, file_name, split=True)
            else:
                convert(wrapper, files, file_name, split=False)
            for key, blocks in files.items():
                if len(blocks) == 1 and blocks[0].startswith("# "):
                    continue  # the title of a part whose text is all in its subparts
                target = out / "docs" / f"{key}.md"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("\n\n".join(blocks) + "\n", encoding="utf-8", newline="\n")
    (out / "licence").mkdir(parents=True, exist_ok=True)
    (out / "licence" / "NOTICE.md").write_text(source["notice"] + "\n", encoding="utf-8", newline="\n")


# --- the catalogue ---

def origin(source: dict[str, Any]) -> str:
    if "date" in source:
        return f"[eCFR](https://www.ecfr.gov/) of {source['date']}"
    return ", ".join(f"[{p['repo']}](https://github.com/{p['repo']}/tree/{p['commit']}) `{p['commit'][:10]}`"
                     for p in source["repos"])


def catalogue(sources: list[dict[str, Any]]) -> None:
    rows = ["# Catalogue", "", "Written by `tools/build.py` from `sources.json`.", "",
            "| Folder | What it is | Licence | Files | KB | Changes | Source |",
            "|---|---|---|---:|---:|---:|---|"]
    for s in sources:
        docs = [p for p in (ROOT / "data" / s["id"] / "docs").rglob("*") if p.is_file()]
        size = sum(p.stat().st_size for p in docs) // 1024
        changes = ROOT / "data" / s["id"] / "changes.jsonl"
        count = len(changes.read_text(encoding="utf-8").splitlines()) if changes.exists() else 0
        rows.append(f"| `data/{s['id']}` | {s['title']} | {s['licence']} | {len(docs)} | {size} | {count} "
                    f"| {origin(s)} |")
    (ROOT / "CATALOGUE.md").write_text("\n".join(rows) + "\n", encoding="utf-8", newline="\n")
    lines = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(ROOT).as_posix()}"
             for p in sorted((ROOT / "data").rglob("*")) if p.is_file()]
    (ROOT / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", nargs="*", help="IDs from sources.json; all when left out")
    parser.add_argument("--version", help="another commit or date, for one source; needs --out")
    parser.add_argument("--out", type=Path, help="folder to write to instead of data/")
    args = parser.parse_args()
    sources = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
    chosen = [s for s in sources if not args.source or s["id"] in args.source]
    if len(chosen) != (len(args.source) or len(sources)):
        parser.error("unknown source; see sources.json")
    if args.version and (len(chosen) != 1 or not args.out):
        parser.error("--version needs one source and --out")
    for s in chosen:
        out = (args.out or ROOT / "data") / s["id"]
        for old in ("docs", "licence"):
            shutil.rmtree(out / old, ignore_errors=True)
        (build_ecfr if "date" in s else build_git)(s, args.version, out)
        print(f"{s['id']}: {sum(1 for p in (out / 'docs').rglob('*') if p.is_file())} files")
    if not args.out:
        catalogue(sources)


if __name__ == "__main__":
    main()
