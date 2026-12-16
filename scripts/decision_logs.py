#!/usr/bin/env python3
"""Check, and with --fix repair, the decision logs in docs/root/dev/decisions.

Each decision is its own file, at a path its ID determines:
`<prefix>/<id>.md`, lowercase (AGT-019 is `agt/agt-019.md`), whose first line
is `# <ID> — <decision>`. Each prefix has one area page beside the
directories (`chat-agent.md` for `agt/`) whose index tables sit between
`<!-- decision-index:<prefix> -->` and `<!-- /decision-index -->`. Checks:

- every entry file is named for the ID in its heading, under its prefix;
- every entry states `**Applies to:**`, unless its heading says it was
  superseded;
- every prefix has exactly one area page, which lists each of its entries
  exactly once, with the title the entry has, and globs them into a toctree;
- a Markdown link to an entry -- to `…#agt-019` (or a heading slug such as
  `#agt-019-what-a-call-…`) on a page, or with link text
  that is exactly an ID, pointing into the logs -- links the entry's file;
- every ID cited in a tracked file exists (CHANGELOG.md excepted: it records
  IDs as they were).

--fix rewrites index rows (titles, links, ID order), fills an area page's
index when it has only one table, and repoints links. An area page with several
tables (one per topic) needs a new entry placed in one of them by hand. --fix
never edits an entry. Standard library only; run from anywhere.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DECISIONS = REPO / "docs" / "root" / "dev" / "decisions"

TITLE_RE = re.compile(r"\A# (?P<id>[A-Z]+-\d{3}) — (?P<title>.+)$", re.MULTILINE)
BLOCK_RE = re.compile(
    r"<!-- decision-index:(?P<prefix>[a-z]+) -->\n(?P<rows>.*?)<!-- /decision-index -->\n",
    re.DOTALL,
)
ROW_ID_RE = re.compile(r"^\| \[(?P<id>[A-Z]+-\d{3})\]", re.MULTILINE)

# Files whose Markdown links are checked, beside everything under docs/root.
LINKED_DOCS = ("AGENTS.MD", "README.md", "CONTRIBUTING.md", "PRODUCT.md")
CITATION_SUFFIXES = {
    ".md", ".MD", ".py", ".ts", ".tsx", ".yaml", ".yml", ".toml", ".sh", ".rst",
}  # fmt: skip
CITATION_EXCLUDE = {"CHANGELOG.md"}


@dataclass
class Entry:
    id: str
    title: str
    path: Path

    @property
    def prefix(self) -> str:
        return self.id.split("-")[0].lower()


def rel(target: Path, source: Path) -> str:
    """The link from the file ``source`` to ``target``."""
    return Path(os.path.relpath(target, source.parent)).as_posix()


def show(path: Path) -> str:
    return path.relative_to(REPO).as_posix()


def sort_key(entry_id: str) -> tuple[str, int]:
    prefix, number = entry_id.split("-")
    return prefix, int(number)


def collect() -> tuple[list[Entry], list[str]]:
    entries: list[Entry] = []
    problems: list[str] = []
    for path in sorted(DECISIONS.glob("*/*.md")):
        text = path.read_text()
        m = TITLE_RE.match(text)
        if m is None:
            problems.append(f"{show(path)}: first line is not `# <ID> — <decision>`")
            continue
        entry = Entry(m["id"], m["title"], path)
        expected = DECISIONS / entry.prefix / f"{entry.id.lower()}.md"
        if path != expected:
            problems.append(f"{show(path)}: holds {entry.id}, so belongs at {show(expected)}")
        if "superseded" not in entry.title.lower() and "**Applies to:**" not in text:
            problems.append(f"{show(path)}: {entry.id} has no **Applies to:** line")
        entries.append(entry)
    return entries, problems


def index_row(entry: Entry, page: Path) -> str:
    title = entry.title.replace("|", r"\|")
    return f"| [{entry.id}]({rel(entry.path, page)}) | {title} |"


def render_area(page: Path, text: str, entries: list[Entry]) -> tuple[str, list[str]]:
    """The area page as --fix would write it, and what --fix cannot repair."""
    problems: list[str] = []
    blocks = list(BLOCK_RE.finditer(text))
    prefix = blocks[0]["prefix"]
    by_id = {e.id: e for e in entries if e.prefix == prefix}
    listed = [m["id"] for b in blocks for m in ROW_ID_RE.finditer(b["rows"])]
    single = len(blocks) == 1

    for entry_id in sorted(set(listed) - set(by_id), key=sort_key):
        problems.append(f"{show(page)}: lists {entry_id}, which has no entry file")
    for entry_id in sorted({i for i in listed if listed.count(i) > 1}, key=sort_key):
        problems.append(f"{show(page)}: lists {entry_id} more than once")
    if not single:
        for entry_id in sorted(set(by_id) - set(listed), key=sort_key):
            problems.append(f"{show(page)}: {entry_id} is in no index table; add a row for it under its topic")

    def table(m: re.Match[str]) -> str:
        ids = list(by_id) if single else [i for i in ROW_ID_RE.findall(m["rows"]) if i in by_id]
        rows = [index_row(by_id[i], page) for i in sorted(dict.fromkeys(ids), key=sort_key)]
        head = ["| ID | Decision |", "|----|----------|"]
        body = "\n".join(head + rows)
        return f"<!-- decision-index:{prefix} -->\n{body}\n<!-- /decision-index -->\n"

    if f"\n{prefix}/*\n" not in text:
        problems.append(f"{show(page)}: needs a glob toctree of `{prefix}/*`")
    return BLOCK_RE.sub(table, text), problems


def area_pages() -> tuple[dict[str, Path], list[str]]:
    pages: dict[str, Path] = {}
    problems: list[str] = []
    for page in sorted(DECISIONS.glob("*.md")):
        prefixes = {m["prefix"] for m in BLOCK_RE.finditer(page.read_text())}
        if len(prefixes) > 1:
            problems.append(f"{show(page)}: index tables for more than one prefix")
        for prefix in prefixes:
            if prefix in pages:
                problems.append(f"{prefix}/ has two area pages: {show(pages[prefix])}, {show(page)}")
            pages.setdefault(prefix, page)
    return pages, problems


def link_files() -> list[Path]:
    files = [REPO / name for name in LINKED_DOCS if (REPO / name).exists()]
    for dirpath, _, names in os.walk(REPO / "docs" / "root"):
        files += [Path(dirpath) / n for n in names if n.endswith(".md")]
    return sorted(set(files))


def fix_links(path: Path, text: str, by_id: dict[str, Entry], prefixes: str) -> tuple[str, list[str]]:
    """Point every link to an entry at the entry's own file."""
    problems: list[str] = []
    anchored = re.compile(
        r"\]\((?P<target>[^()\s#]*)#(?P<anchor>(?:" + prefixes.lower() + r")-\d{3})(?:-[a-z0-9-]+)?\)"
    )
    by_text = re.compile(r"\[(?P<tick>`?)(?P<id>(?:" + prefixes + r")-\d{3})(?P=tick)\]\((?P<target>[^()\s]+)\)")

    def on_anchored(m: re.Match[str]) -> str:
        entry = by_id.get(m["anchor"].upper())
        if entry is None:
            problems.append(f"{show(path)}: link to unknown entry #{m['anchor']}")
            return m[0]
        return f"]({rel(entry.path, path)})"

    def on_text(m: re.Match[str]) -> str:
        target = m["target"].partition("#")[0]
        if not target or target.startswith(("http:", "https:")):
            return m[0]
        if not (path.parent / target).resolve().is_relative_to(DECISIONS):
            return m[0]
        entry = by_id.get(m["id"])
        if entry is None:
            return m[0]  # reported as an unknown citation
        return f"[{m['tick']}{m['id']}{m['tick']}]({rel(entry.path, path)})"

    fixed = by_text.sub(on_text, anchored.sub(on_anchored, text))
    return fixed, problems


def check_citations(by_id: dict[str, Entry], prefixes: str) -> list[str]:
    cited = re.compile(r"\b(?:" + prefixes + r")-\d{3}\b")
    try:
        listed = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=REPO,
            capture_output=True,
            check=True,
        ).stdout.decode()
    except (OSError, subprocess.CalledProcessError):
        return ["cannot list files with git; citations not checked"]
    problems: list[str] = []
    for name in sorted(set(filter(None, listed.split("\0")))):
        path = REPO / name
        if Path(name).name in CITATION_EXCLUDE or path.suffix not in CITATION_SUFFIXES:
            continue
        if path.is_symlink() or not path.is_file():
            continue
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for m in cited.finditer(line):
                if m[0] not in by_id:
                    problems.append(f"{name}:{lineno}: cites {m[0]}, which no log defines")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="Check the decision logs.")
    parser.add_argument("--fix", action="store_true", help="rewrite index tables and links")
    args = parser.parse_args()

    entries, problems = collect()
    by_id: dict[str, Entry] = {}
    for e in entries:
        by_id.setdefault(e.id, e)
    prefixes = "|".join(sorted({e.id.split("-")[0] for e in entries}))
    texts: dict[Path, str] = {}
    stale: list[Path] = []

    def update(path: Path, fixed: str, original: str, what: str) -> None:
        texts[path] = fixed
        if fixed != original and path not in stale:
            stale.append(path)
            if not args.fix:
                problems.append(f"{show(path)}: {what} (run scripts/decision_logs.py --fix)")

    pages, page_problems = area_pages()
    problems += page_problems
    for prefix in sorted({e.prefix for e in entries} - set(pages)):
        problems.append(f"{prefix}/ has no area page with a `decision-index:{prefix}` table")
    for page in sorted(set(pages.values())):
        original = page.read_text()
        rendered, area_problems = render_area(page, original, entries)
        problems += area_problems
        update(page, rendered, original, "index table out of date")

    for path in link_files():
        original = path.read_text()
        text = texts.get(path, original)
        fixed, link_problems = fix_links(path, text, by_id, prefixes)
        problems += link_problems
        if fixed != text:
            update(path, fixed, original, "a link to an entry does not name its file")

    problems += check_citations(by_id, prefixes)

    if args.fix:
        for path in stale:
            path.write_text(texts[path])  # one write per file
            print(f"fixed {show(path)}")
    for problem in dict.fromkeys(problems):
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
