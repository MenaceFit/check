"""Title matching: decides whether a listing title really matches the user's keywords.

eBay's own matching is loose (the official API even returns listings containing only
ONE of the words), so a client-side check is needed for precision. It must not cost
recall either, hence a tolerant matcher:

* accents, case, punctuation and spacing are ignored: ``PS5`` = ``ps-5`` = ``PS 5``,
  ``iPhone15`` = ``iphone 15``, ``Pokémon`` = ``pokemon``;
* well-known equivalent names are accepted: ``ps5`` = ``playstation 5``;
* eBay query syntax is understood: ``"exact phrase"``, ``(ps5, playstation 5)`` for
  alternatives, ``-word`` / ``-(a, b)`` to exclude.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .textutils import normalize

# Groups of names that refer to the same thing (all lower-case, accent-free).
ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("ps5", "playstation 5"),
    ("ps4", "playstation 4"),
    ("ps3", "playstation 3"),
    ("ps2", "playstation 2"),
    ("ps1", "playstation 1", "psone", "ps one"),
    ("psp", "playstation portable"),
    ("ps vita", "playstation vita", "psvita"),
    ("xbox series x", "xsx"),
    ("xbox series s", "xss"),
    ("gameboy", "game boy"),
    ("airpods", "air pods"),
    ("macbook", "mac book"),
    ("t-shirt", "tshirt", "tee shirt"),
)

_SEPARATORS = re.compile(r"[\W_]+", re.UNICODE)
_PIECES = re.compile(r"[^\W\d_]+|\d+", re.UNICODE)
_QUERY_TOKENS = re.compile(r'-?\([^)]*\)|-?"[^"]+"|\S+')


_LETTER_DIGIT = re.compile(r"(?<=[^\W\d_])(?=\d)|(?<=\d)(?=[^\W\d_])", re.UNICODE)


def normalize_title(text: str) -> str:
    """Lower-case, no accents, punctuation -> space, letters and digits split (``iphone15`` -> ``iphone 15``)."""
    return _LETTER_DIGIT.sub(" ", _SEPARATORS.sub(" ", normalize(text))).strip()


def _normalize_term(text: str) -> str:
    return _SEPARATORS.sub(" ", normalize(text)).strip()


_ALIASES: dict[str, tuple[str, ...]] = {}
for _group in ALIAS_GROUPS:
    _normalized = tuple(dict.fromkeys(_normalize_term(a) for a in _group))
    for _alias in _normalized:
        _ALIASES[_alias] = _normalized
_MULTIWORD_ALIASES = sorted((a for a in _ALIASES if " " in a), key=len, reverse=True)


def _term_regex(term: str) -> re.Pattern[str] | None:
    """``iphone 15 pro`` -> matches ``iphone 15 pro`` / ``iphone15pro`` / ``iphone-15 pro`` (whole words)."""
    pieces = _PIECES.findall(term)
    if not pieces:
        return None
    body = r"\s*".join(re.escape(p) for p in pieces)
    return re.compile(r"(?<!\w)" + body + r"(?!\w)")


@dataclass(slots=True)
class TermGroup:
    """A required (or excluded) concept: matched when ANY of its alternatives is in the title."""

    label: str
    patterns: list[re.Pattern[str]] = field(default_factory=list)

    def matches(self, normalized_title: str) -> bool:
        return any(p.search(normalized_title) for p in self.patterns)


def _group(alternatives: list[str], label: str | None = None) -> TermGroup | None:
    expanded: list[str] = []
    for alt in alternatives:
        norm = _normalize_term(alt)
        if not norm:
            continue
        expanded.extend(_ALIASES.get(norm, (norm,)))
    patterns = [p for p in (_term_regex(a) for a in dict.fromkeys(expanded)) if p is not None]
    if not patterns:
        return None
    return TermGroup(label or " / ".join(a.strip() for a in alternatives if a.strip()), patterns)


def _protect_multiword_aliases(query: str) -> str:
    """Keep ``playstation 5`` together so it can match ``ps5`` (it would otherwise be 2 words)."""
    for alias in _MULTIWORD_ALIASES:
        words = alias.split()
        pattern = r"(?<![\w\"])" + r"[\s\-_.]+".join(re.escape(w) for w in words) + r"(?![\w\"])"
        query = re.sub(pattern, f'"{alias}"', query, flags=re.IGNORECASE)
    return query


@dataclass(slots=True)
class ParsedQuery:
    required: list[TermGroup]
    excluded: list[TermGroup]


def parse_query(query: str) -> ParsedQuery:
    """Parse eBay-style keywords into required and excluded term groups."""
    required: list[TermGroup] = []
    excluded: list[TermGroup] = []
    for raw in _QUERY_TOKENS.findall(_protect_multiword_aliases(normalize(query))):
        negative = raw.startswith("-") and len(raw) > 1
        token = raw[1:] if negative else raw
        if token.startswith("(") and token.endswith(")"):
            alternatives = [a.strip().strip('"') for a in token[1:-1].split(",")]
        elif token.startswith('"') and token.endswith('"'):
            alternatives = [token.strip('"')]
        else:
            if token.upper() in ("OR", "AND", "|", "&"):
                continue
            alternatives = [token]
        group = _group(alternatives)
        if group is not None:
            (excluded if negative else required).append(group)
    return ParsedQuery(required, excluded)


def exclusion_group(word: str) -> TermGroup | None:
    return _group([word])
