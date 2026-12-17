"""The searchable text of a report: what full-text search indexes. Pure: no I/O.

A report is mostly Cypher and short labels, so its text is read field by field
rather than rendered: the name, row names, panel captions, markdown (split at
headings, then paragraphs), and every query it runs.
"""

import re
from dataclasses import dataclass
from typing import Any

#: Bump when what this module extracts changes; stored rows from an older
#: version are rebuilt at startup.
INDEX_VERSION = "2"

#: Upper bound, in characters, on one indexed piece of text.
MAX_CHUNK_CHARS = 2000
#: Upper bound, in characters, on the heading stored with a piece.
MAX_HEADING_CHARS = 200

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


@dataclass(frozen=True)
class TextChunk:
    #: name | heading | caption | markdown | cypher
    kind: str
    heading: str | None
    text: str


def _hard_wrap(text: str, max_chars: int) -> list[str]:
    pieces: list[str] = []
    while len(text) > max_chars:
        cut = text.rfind(" ", 0, max_chars)
        if cut <= 0:
            cut = max_chars
        pieces.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        pieces.append(text)
    return pieces


def _pack(paragraphs: list[str], max_chars: int) -> list[str]:
    """Join paragraphs into pieces of at most ``max_chars``, splitting only oversized ones."""
    pieces: list[str] = []
    current = ""
    for paragraph in paragraphs:
        for part in _hard_wrap(paragraph, max_chars):
            if current and len(current) + 2 + len(part) > max_chars:
                pieces.append(current)
                current = part
            else:
                current = f"{current}\n\n{part}" if current else part
    if current:
        pieces.append(current)
    return pieces


def chunk_markdown(markdown: str, max_chars: int = MAX_CHUNK_CHARS) -> list[tuple[str | None, str]]:
    """Split markdown into ``(heading, text)`` pieces of at most ``max_chars``.

    Headings start a new section and travel with each piece of it, so a hit on a
    paragraph can say which part of the document it came from.
    """
    sections: list[tuple[str | None, list[str]]] = [(None, [])]
    paragraph: list[str] = []
    in_fence = False

    def flush() -> None:
        if paragraph:
            sections[-1][1].append("\n".join(paragraph).strip())
            paragraph.clear()

    for line in markdown.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            paragraph.append(line)
            continue
        heading = None if in_fence else _HEADING.match(line)
        if heading:
            flush()
            sections.append((heading.group(2).strip() or None, []))
        elif not in_fence and not line.strip():
            flush()
        else:
            paragraph.append(line)
    flush()

    return [
        (heading, piece) for heading, paragraphs in sections for piece in _pack([p for p in paragraphs if p], max_chars)
    ]


def _dicts(value: Any) -> list[dict[str, Any]]:
    """The dict items of ``value`` if it is a list; nothing otherwise."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def report_chunks(name: str, config: Any, max_chars: int = MAX_CHUNK_CHARS) -> list[TextChunk]:
    """Everything searchable in a report, starting with its name.

    Total over any JSON: stored configs were never validated, so a field of the
    wrong type is skipped and the rest is still indexed. It never raises.

    Every piece is bounded, whatever field it came from: text longer than
    ``max_chars`` is split into several pieces and a heading is cut to
    ``MAX_HEADING_CHARS``. Indexing shares the report save's transaction, so an
    unbounded piece could make a valid save fail.
    """
    chunks: list[TextChunk] = []

    def add(kind: str, heading: str | None, text: str) -> None:
        bounded_heading = heading[:MAX_HEADING_CHARS] if heading else heading
        for piece in _hard_wrap(text, max_chars):
            chunks.append(TextChunk(kind, bounded_heading, piece))

    if title := _text(name):
        add("name", None, title)
    if not isinstance(config, dict):
        return chunks
    raw_queries = config.get("queries")
    queries: dict[str, Any] = raw_queries if isinstance(raw_queries, dict) else {}
    for query_name, cypher in queries.items():
        if cypher_text := _text(cypher):
            add("cypher", str(query_name), cypher_text)

    for item in _dicts(config.get("inputs")):
        cypher_text = _text(item.get("cypher"))
        if cypher_text and cypher_text not in queries:
            add("cypher", _text(item.get("label")), cypher_text)

    for row in _dicts(config.get("rows")):
        row_name = _text(row.get("name"))
        if row_name:
            add("heading", None, row_name)
        for panel in _dicts(row.get("panels")):
            caption = _text(panel.get("caption"))
            heading = caption or row_name
            if caption:
                add("caption", row_name, caption)
            if markdown := _text(panel.get("markdown")):
                for section, piece in chunk_markdown(markdown, max_chars):
                    add("markdown", section or heading, piece)
            for key in ("cypher", "details_cypher"):
                cypher_text = _text(panel.get(key))
                # A reference to a named query is already indexed under its name.
                if cypher_text and cypher_text not in queries:
                    add("cypher", heading, cypher_text)
    return chunks
