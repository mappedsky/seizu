"""What a query the database refused to plan may have wrong, from its text.

When ``EXPLAIN`` fails, the validator stops before its schema checks, and
ArcadeDB in production mode does not say why it failed (GE-007). These hints
come from the query's text alone, checked against names Seizu already has: the
cached graph schema and the server's function list. Nothing from the query is
run. Each hint says what may be wrong, never that it is: a query can fail for a
reason none of them covers, and one can name something that is not the reason.

Covered: brackets, strings, comments and backticks left open or closed wrongly;
functions the server does not have; and labels, relationship types and property
keys the graph does not have, where the query uses them in a pattern, a label
predicate, a pattern's property map, or as a property of a variable a pattern
binds. Property keys only while a fresh schema is cached.
"""

import bisect
import difflib
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from reporting.services import reporting_neo4j

logger = logging.getLogger(__name__)

# Past this many, the rest are left out: the first few are what a repair needs.
_MAX_HINTS = 12
# How much less alike than the closest known name another may be and still be suggested.
_SUGGESTION_MARGIN = 0.1

# Words that may come before "(" without making it a function call, and
# functions that are syntax rather than entries in the server's function list.
_KEYWORDS = frozenset(
    word.lower()
    for word in (
        "ALL ALLSHORTESTPATHS AND ANY AS ASC ASCENDING BY CALL CASE COLLECT CONTAINS COUNT CREATE DELETE DESC "
        "DESCENDING DETACH DISTINCT ELSE END ENDS EXISTS EXTRACT FILTER FINISH FOREACH FROM IN IS LIMIT LOAD MATCH "
        "MERGE NEXT NONE NOT OF OFFSET ON OPTIONAL OR ORDER PATH PATHS REDUCE REMOVE RETURN SET SHORTEST "
        "SHORTESTPATH SINGLE SKIP STARTS THEN UNION UNWIND USE USING WHEN WHERE WITH XOR YIELD"
    ).split()
)
# Words before "{" that open a subquery rather than a map.
_BLOCK_KEYWORDS = frozenset({"call", "collect", "count", "exists"})


@dataclass(frozen=True)
class _Token:
    kind: str  # "name", "quoted" (backticked), "string", "number", "param" or "punct"
    text: str  # a name without its backticks; the character itself for punctuation
    offset: int

    @property
    def is_name(self) -> bool:
        return self.kind in ("name", "quoted")

    def word(self) -> str:
        """The token as a keyword, lower case; empty for anything a keyword cannot be."""
        return self.text.lower() if self.kind == "name" else ""

    def punct(self, characters: str) -> bool:
        return self.kind == "punct" and self.text in characters


@dataclass
class _Found:
    """What the query names, in order of appearance."""

    labels: list[str]
    relationship_types: list[str]
    property_keys: list[str]
    functions: list[str]


class _Position:
    """Line and column (from 1) of an offset in the query."""

    def __init__(self, query: str) -> None:
        self._line_starts = [0] + [index + 1 for index, character in enumerate(query) if character == "\n"]

    def __call__(self, offset: int) -> str:
        line = bisect.bisect_right(self._line_starts, offset)
        return f"line {line}, column {offset - self._line_starts[line - 1] + 1}"


def _scan(query: str, where: _Position) -> tuple[list[_Token], list[str]]:
    """Split ``query`` into tokens, with a problem for a string, comment or backtick left open."""
    tokens: list[_Token] = []
    index, length = 0, len(query)
    while index < length:
        character = query[index]
        pair = query[index : index + 2]
        if character.isspace():
            index += 1
        elif pair == "//":
            end = query.find("\n", index)
            index = length if end < 0 else end
        elif pair == "/*":
            end = query.find("*/", index + 2)
            if end < 0:
                return tokens, [f"The comment opened at {where(index)} is never closed."]
            index = end + 2
        elif character in "'\"":
            end = index + 1
            while end < length and query[end] != character:
                end += 2 if query[end] == "\\" else 1
            if end >= length:
                return tokens, [f"The string opened at {where(index)} is never closed."]
            tokens.append(_Token("string", "", index))
            index = end + 1
        elif character == "`":
            end = index + 1
            while True:
                end = query.find("`", end)
                if end < 0:
                    return tokens, [f"The backtick at {where(index)} is never closed."]
                if query[end + 1 : end + 2] != "`":
                    break
                end += 2
            tokens.append(_Token("quoted", query[index + 1 : end].replace("``", "`"), index))
            index = end + 1
        elif character == "$":
            end = index + 1
            if query[end : end + 1] == "`":
                closing = query.find("`", end + 1)
                end = length if closing < 0 else closing + 1
            else:
                while end < length and (query[end].isalnum() or query[end] == "_"):
                    end += 1
            tokens.append(_Token("param", query[index:end], index))
            index = end
        elif character.isalpha() or character == "_":
            end = index + 1
            while end < length and (query[end].isalnum() or query[end] == "_"):
                end += 1
            tokens.append(_Token("name", query[index:end], index))
            index = end
        elif character.isdigit():
            end = index + 1
            while end < length and (query[end].isalnum() or query[end] == "_"):
                end += 1
            if query[end : end + 1] == "." and query[end + 1 : end + 2].isdigit():
                end += 1
                while end < length and (query[end].isalnum() or query[end] == "_"):
                    end += 1
            tokens.append(_Token("number", query[index:end], index))
            index = end
        else:
            tokens.append(_Token("punct", character, index))
            index += 1
    return tokens, []


_CLOSES = {")": "(", "]": "[", "}": "{"}


def _bracket_problems(tokens: list[_Token], where: _Position) -> list[str]:
    """The first bracket closed by the wrong one, closing nothing, or left open."""
    stack: list[_Token] = []
    for token in tokens:
        if token.punct("([{"):
            stack.append(token)
        elif token.punct(")]}"):
            if not stack:
                return [f"The `{token.text}` at {where(token.offset)} closes nothing."]
            opener = stack.pop()
            if opener.text != _CLOSES[token.text]:
                return [
                    f"The `{token.text}` at {where(token.offset)} does not match the "
                    f"`{opener.text}` at {where(opener.offset)}."
                ]
    if stack:
        return [f"The `{stack[-1].text}` at {where(stack[-1].offset)} is never closed."]
    return []


def _call_name(tokens: list[_Token], paren: int) -> tuple[str, bool] | None:
    """The dotted name a ``(`` calls, and whether it is a procedure; None when it calls nothing."""
    end = paren - 1
    if end < 0 or not tokens[end].is_name:
        return None
    start = end
    while start >= 2 and tokens[start - 1].punct(".") and tokens[start - 2].is_name:
        start -= 2
    if start == end and tokens[end].word() in _KEYWORDS:
        return None
    name = ".".join(token.text for token in tokens[start : end + 1 : 2])
    procedure = start > 0 and tokens[start - 1].word() == "call"
    return name, procedure


def _names(tokens: list[_Token]) -> _Found:
    """Labels, relationship types, property keys and functions the query names."""
    found = _Found([], [], [], [])
    # What each open bracket is: "top" (the query or a subquery), "pattern" (a
    # node pattern or parenthesized expression), "rel", "list", "call",
    # "propmap" (a pattern's property map) or "map".
    frames = ["top"]
    bound: set[str] = set()
    count = len(tokens)

    def at(index: int) -> _Token | None:
        return tokens[index] if 0 <= index < count else None

    def label_expression(start: int, frame: str) -> None:
        target = found.relationship_types if frame == "rel" else found.labels
        # Alternatives (`A|B`) and conjunctions (`A&B`) in patterns only: in a
        # list comprehension, `|` starts the projection.
        joins = ":|&" if frame in ("pattern", "rel") else ":"
        index = start
        while (token := at(index)) is not None:
            while token is not None and token.punct("!"):
                index += 1
                token = at(index)
            if token is None or not token.is_name:
                return
            target.append(token.text)
            following = at(index + 1)
            if following is None or not following.punct(joins):
                return
            index += 2
            if following.text == "|" and (colon := at(index)) is not None and colon.punct(":"):
                index += 1

    for index, token in enumerate(tokens):
        previous, following = at(index - 1), at(index + 1)
        frame = frames[-1]
        if token.is_name and following is not None and following.punct("."):
            # The property of a variable a pattern bound, unless the dotted
            # name is a function's.
            prop = at(index + 2)
            after = at(index + 3)
            starts_chain = previous is None or not previous.punct(".")
            if (
                starts_chain
                and token.text in bound
                and prop is not None
                and prop.is_name
                and not (after is not None and after.punct("("))
            ):
                found.property_keys.append(prop.text)
            continue
        if token.kind != "punct":
            continue
        if token.text == "(":
            call = _call_name(tokens, index)
            if call is not None:
                frames.append("call")
                name, procedure = call
                if not procedure:
                    found.functions.append(name)
                continue
            frames.append("pattern")
            variable, after = at(index + 1), at(index + 2)
            if variable is not None and variable.is_name and after is not None and after.punct(":){"):
                bound.add(variable.text)
            elif variable is not None and variable.is_name and after is not None and after.word() == "where":
                bound.add(variable.text)
        elif token.text == "[":
            relationship = previous is not None and previous.punct("-")
            frames.append("rel" if relationship else "list")
            variable, after = at(index + 1), at(index + 2)
            if relationship and variable is not None and variable.is_name and after is not None:
                if after.punct(":]*{") or after.word() == "where":
                    bound.add(variable.text)
        elif token.text == "{":
            if frame in ("pattern", "rel"):
                frames.append("propmap")
            elif previous is not None and (previous.word() in _BLOCK_KEYWORDS or previous.punct(")")):
                frames.append("top")
            elif previous is None:
                frames.append("top")
            else:
                frames.append("map")
        elif token.text in ")]}":
            if len(frames) > 1:
                frames.pop()
        elif token.text == ":":
            if (following is not None and following.punct(":")) or (previous is not None and previous.punct(":")):
                continue  # `::`, a type cast
            if frame == "propmap":
                if previous is not None and previous.is_name:
                    found.property_keys.append(previous.text)
            elif frame in ("pattern", "rel", "list", "top"):
                if previous is not None and (previous.is_name or previous.punct("([")):
                    label_expression(index + 1, frame)
    return found


def _suggestion(name: str, known: Iterable[str]) -> str:
    """``; did you mean ...?`` naming known names close to ``name``, or a full stop."""
    by_lower: dict[str, str] = {}
    for candidate in known:
        by_lower.setdefault(candidate.lower(), candidate)
    same = by_lower.get(name.lower())
    if same is not None and same != name:
        matches = [same]
    else:
        lowered = name.lower()
        scored = [
            (difflib.SequenceMatcher(None, lowered, match).ratio(), match)
            for match in difflib.get_close_matches(lowered, list(by_lower), n=3)
        ]
        # Only those about as close as the closest: one clear match is named alone.
        best = max((score for score, _ in scored), default=0.0)
        matches = [by_lower[match] for score, match in scored if score >= best - _SUGGESTION_MARGIN]
    if not matches:
        return "."
    return "; did you mean " + " or ".join(f"`{match}`" for match in matches) + "?"


def _unknown(names: Iterable[str], known: set[str], *, case_sensitive: bool = True) -> list[str]:
    """``names`` not in ``known``, each once, in order."""
    compare = known if case_sensitive else {name.lower() for name in known}
    seen: set[str] = set()
    unknown = []
    for name in names:
        key = name if case_sensitive else name.lower()
        if key in seen or key in compare:
            continue
        seen.add(key)
        unknown.append(name)
    return unknown


def hints(
    query: str,
    *,
    labels: Iterable[str] = (),
    relationship_types: Iterable[str] = (),
    property_keys: Iterable[str] = (),
    functions: Iterable[str] = (),
) -> list[str]:
    """What may be wrong with ``query``, from its text and the names the graph and server have.

    A kind of name the caller has none of (an empty graph, a schema that could
    not be read) is not checked, rather than reported as missing everywhere.
    """
    where = _Position(query)
    tokens, problems = _scan(query, where)
    if not problems:
        problems = _bracket_problems(tokens, where)
    found = _names(tokens)
    checks = (
        ("function", "on this database", found.functions, set(functions), False),
        ("label", "in this graph", found.labels, set(labels), True),
        ("relationship type", "in this graph", found.relationship_types, set(relationship_types), True),
        ("property", "in this graph", found.property_keys, set(property_keys), True),
    )
    for kind, place, names, known, case_sensitive in checks:
        if not known:
            continue
        for name in _unknown(names, known, case_sensitive=case_sensitive):
            if len(problems) >= _MAX_HINTS:
                return problems
            problems.append(f"No {kind} `{name}` {place}{_suggestion(name, known)}")
    return problems[:_MAX_HINTS]


async def hints_for(query: str) -> list[str]:
    """:func:`hints` against the graph's names and the server's functions; what cannot be read is not checked.

    Property keys are checked only while a fresh schema is cached: reading
    them can read every node (GE-006), too much to explain one failed query.
    """
    schema: dict[str, Any] = reporting_neo4j.cached_graph_schema() or {}
    if not schema:
        try:
            schema = dict(await reporting_neo4j.fetch_label_and_type_names())
        except Exception:
            logger.info("Query hints: the graph's labels and relationship types are unavailable", exc_info=True)
    try:
        functions = await reporting_neo4j.fetch_function_names()
    except Exception:
        logger.info("Query hints: the function list is unavailable", exc_info=True)
        functions = frozenset()
    return hints(
        query,
        labels=schema.get("labels") or (),
        relationship_types=schema.get("relationship_types") or (),
        property_keys=schema.get("property_keys") or (),
        functions=functions,
    )
