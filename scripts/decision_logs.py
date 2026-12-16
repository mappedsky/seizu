#!/usr/bin/env python3
"""Check, and with --fix repair, the decision logs in docs/root/dev/decisions.

A log is any Markdown file under that directory other than index.md. An entry
is a heading `## <ID> — <decision>`, where the ID is an area prefix and a
three-digit number (`AGT-019`). Checks:

- every ID is unique across all logs;
- every entry has an `<a id="agt-019"></a>` anchor, then a blank line, directly
  above its heading, so `#agt-019` resolves on GitHub and in the Sphinx build;
- entries within a file are in ID order;
- every entry states `**Applies to:**`, unless its heading says it was
  superseded;
- each log's generated index table, between `<!-- decision-index -->` and
  `<!-- /decision-index -->`, is current. A log with no entries of its own
  whose sibling directory holds logs (chat-agent.md beside chat-agent/) gets
  an index of every entry in that directory;
- a Markdown link to an entry -- `…#agt-019`, or link text that is exactly an
  ID pointing at a log -- names the file that holds it;
- every ID cited in a tracked file exists (CHANGELOG.md excepted: it records
  IDs as they were).

--fix rewrites anchors, entry order, index tables and link targets. It never
edits entry text, and cannot fix a duplicate ID, a missing Applies-to line or a
citation of an unknown ID. Standard library only; run from anywhere.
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
LOG_INDEX = DECISIONS / "index.md"

HEADING_RE = re.compile(r"^## (?P<id>[A-Z]+-\d{3}) — (?P<title>.+)$", re.MULTILINE)
ANCHOR_LINE_RE = re.compile(r'^<a id="[a-z]+-\d{3}"></a>\n\n?', re.MULTILINE)
INDEX_START = "<!-- decision-index -->"
INDEX_END = "<!-- /decision-index -->"
INDEX_BLOCK_RE = re.compile(re.escape(INDEX_START) + r".*?" + re.escape(INDEX_END) + r"\n", re.DOTALL)

# Files whose Markdown links are checked; logs are included through docs/.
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
    def anchor(self) -> str:
        return self.id.lower()


def log_files() -> list[Path]:
    return sorted(p for p in DECISIONS.rglob("*.md") if p != LOG_INDEX)


def split_entries(text: str) -> tuple[str, list[str]]:
    """Split a log into its preamble and its entries, anchors stripped."""
    text = INDEX_BLOCK_RE.sub("", ANCHOR_LINE_RE.sub("", text))
    starts = [m.start() for m in HEADING_RE.finditer(text)]
    if not starts:
        return text, []
    preamble = text[: starts[0]]
    bounds = starts + [len(text)]
    return preamble, [text[a:b] for a, b in zip(bounds, bounds[1:])]


def rel(target: Path, source: Path) -> str:
    """The link from the file ``source`` to ``target``."""
    return Path(os.path.relpath(target, source.parent)).as_posix()


def show(path: Path) -> str:
    return path.relative_to(REPO).as_posix()


def heading(chunk: str) -> re.Match[str]:
    m = HEADING_RE.match(chunk)
    assert m is not None, chunk[:80]
    return m


def sort_key(entry_id: str) -> tuple[str, int]:
    prefix, number = entry_id.split("-")
    return prefix, int(number)


def index_table(entries: list[Entry], source: Path, aggregate: bool) -> str:
    rows = [INDEX_START]
    if aggregate:
        rows += ["| ID | Decision | Topic |", "|----|----------|-------|"]
    else:
        rows += ["| ID | Decision |", "|----|----------|"]
    for e in sorted(entries, key=lambda e: sort_key(e.id)):
        title = e.title.replace("|", r"\|")
        if aggregate:
            link = f"{rel(e.path, source)}#{e.anchor}"
            topic = f"[{e.path.stem}]({rel(e.path, source)})"
            rows.append(f"| [{e.id}]({link}) | {title} | {topic} |")
        else:
            rows.append(f"| [{e.id}](#{e.anchor}) | {title} |")
    rows.append(INDEX_END)
    return "\n".join(rows) + "\n"


def render_log(path: Path, text: str, entries: list[Entry], all_entries: list[Entry]) -> str:
    """The log as --fix would write it."""
    preamble, chunks = split_entries(text)
    if not chunks:
        sibling = path.with_suffix("")
        if not sibling.is_dir() or INDEX_START not in text:
            return text
        members = [e for e in all_entries if sibling in e.path.parents]
        return INDEX_BLOCK_RE.sub(lambda _: index_table(members, path, True), text)
    chunks.sort(key=lambda c: sort_key(heading(c)["id"]))
    parts = [preamble.rstrip("\n") + "\n\n", index_table(entries, path, False), "\n"]
    for chunk in chunks:
        anchor = heading(chunk)["id"].lower()
        parts.append(f'<a id="{anchor}"></a>\n\n{chunk.rstrip(chr(10))}\n\n')
    return "".join(parts).rstrip("\n") + "\n"


def collect() -> tuple[list[Entry], dict[Path, str], list[str]]:
    entries: list[Entry] = []
    texts: dict[Path, str] = {}
    problems: list[str] = []
    for path in log_files():
        text = path.read_text()
        texts[path] = text
        for m in HEADING_RE.finditer(text):
            entries.append(Entry(m["id"], m["title"], path))
    seen: dict[str, Entry] = {}
    for e in entries:
        if e.id in seen:
            problems.append(
                f"{e.id} is used twice: {show(seen[e.id].path)} and {show(e.path)} "
                "(give the later one the next free number)"
            )
        seen.setdefault(e.id, e)
    return entries, texts, problems


def check_applies_to(path: Path, text: str) -> list[str]:
    problems: list[str] = []
    for chunk in split_entries(text)[1]:
        m = heading(chunk)
        if "superseded" not in m["title"].lower() and "**Applies to:**" not in chunk:
            problems.append(f"{show(path)}: {m['id']} has no **Applies to:** line")
    return problems


def link_files() -> list[Path]:
    files = [REPO / name for name in LINKED_DOCS if (REPO / name).exists()]
    for dirpath, _, names in os.walk(REPO / "docs" / "root"):
        files += [Path(dirpath) / n for n in names if n.endswith(".md")]
    return sorted(set(files))


def fix_links(path: Path, text: str, by_id: dict[str, Entry], prefixes: str) -> tuple[str, list[str]]:
    """Point every link to an entry at the file that holds it."""
    problems: list[str] = []
    anchored = re.compile(r"\]\((?P<target>[^()\s#]*)#(?P<anchor>(?:" + prefixes.lower() + r")-\d{3})\)")
    by_text = re.compile(r"\[(?P<tick>`?)(?P<id>(?:" + prefixes + r")-\d{3})(?P=tick)\]\((?P<target>[^()\s#]+\.md)\)")

    def expected(entry: Entry) -> str:
        return "" if entry.path == path else rel(entry.path, path)

    def on_anchored(m: re.Match[str]) -> str:
        entry = by_id.get(m["anchor"].upper())
        if entry is None:
            problems.append(f"{show(path)}: link to unknown entry #{m['anchor']}")
            return m[0]
        return f"]({expected(entry)}#{entry.anchor})"

    def on_text(m: re.Match[str]) -> str:
        if not (path.parent / m["target"]).resolve().is_relative_to(DECISIONS):
            return m[0]
        entry = by_id.get(m["id"])
        if entry is None:
            return m[0]  # reported as an unknown citation
        return f"[{m['tick']}{m['id']}{m['tick']}]({expected(entry)}#{entry.anchor})"

    fixed = by_text.sub(on_text, anchored.sub(on_anchored, text))
    return fixed, problems


def check_citations(by_id: dict[str, Entry], prefixes: str) -> list[str]:
    cited = re.compile(r"\b(?:" + prefixes + r")-\d{3}\b")
    try:
        listed = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True, check=True).stdout.decode()
    except (OSError, subprocess.CalledProcessError):
        return ["cannot list tracked files with git; citations not checked"]
    problems: list[str] = []
    for name in sorted(filter(None, listed.split("\0"))):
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
    parser.add_argument("--fix", action="store_true", help="rewrite anchors, order, indexes and links")
    args = parser.parse_args()

    entries, texts, problems = collect()
    by_id = {e.id: e for e in entries}
    prefixes = "|".join(sorted({e.id.split("-")[0] for e in entries}))
    stale: list[Path] = []

    for path, text in list(texts.items()):
        own = [e for e in entries if e.path == path]
        rendered = render_log(path, text, own, entries)
        problems += check_applies_to(path, rendered)
        if rendered != text:
            stale.append(path)
            texts[path] = rendered
            if not args.fix:
                problems.append(
                    f"{show(path)}: anchors, entry order or index table out of date "
                    "(run scripts/decision_logs.py --fix)"
                )

    for path in link_files():
        text = texts.get(path) or path.read_text()
        fixed, link_problems = fix_links(path, text, by_id, prefixes)
        problems += link_problems
        if fixed != text:
            texts[path] = fixed
            if path not in stale:
                stale.append(path)
            if not args.fix:
                problems.append(
                    f"{show(path)}: a link to an entry names the wrong file (run scripts/decision_logs.py --fix)"
                )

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
