"""A small, lossless SQL tokenizer for Oracle SQL.

The tokenizer never drops characters: ``render(tokenize(text)) == text`` for any
input. That property lets every conversion pass work on tokens while keeping
the user's formatting and comments intact.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence

__all__ = [
    "Token",
    "tokenize",
    "render",
    "next_sig",
    "prev_sig",
    "match_paren",
    "split_top_level",
    "strip_trivia",
]


@dataclass(frozen=True)
class Token:
    kind: str  # ws | comment | string | qident | word | number | op
    text: str
    line: int = 0

    @property
    def upper(self) -> str:
        return self.text.upper()

    @property
    def is_trivia(self) -> bool:
        return self.kind in ("ws", "comment")

    def is_word(self, *words: str) -> bool:
        return self.kind == "word" and (not words or self.text.upper() in words)


_WS = re.compile(r"\s+")
_LINE_COMMENT = re.compile(r"--[^\n]*")
_BLOCK_COMMENT = re.compile(r"/\*.*?(?:\*/|\Z)", re.S)
_STRING = re.compile(r"[nN]?'(?:[^']|'')*(?:'|\Z)", re.S)
_QQUOTE = re.compile(r"[nN]?[qQ]'(.)", re.S)
_QIDENT = re.compile(r'"(?:[^"]|"")*(?:"|\Z)')
_NUMBER = re.compile(r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_WORD = re.compile(r"[^\W\d][\w$#]*")
_OUTER_JOIN = re.compile(r"\(\s*\+\s*\)")
_MULTI_OPS = ("||", "<>", "!=", "^=", "<=", ">=", ":=", "=>", "..")
_Q_CLOSERS = {"[": "]", "{": "}", "(": ")", "<": ">"}


def tokenize(text: str) -> List[Token]:
    tokens: List[Token] = []
    pos = 0
    line = 1
    n = len(text)

    def add(kind: str, value: str) -> None:
        nonlocal line
        tokens.append(Token(kind, value, line))
        line += value.count("\n")

    while pos < n:
        ch = text[pos]
        m = _WS.match(text, pos)
        if m:
            add("ws", m.group())
            pos = m.end()
            continue
        if text.startswith("--", pos):
            m = _LINE_COMMENT.match(text, pos)
            add("comment", m.group())
            pos = m.end()
            continue
        if text.startswith("/*", pos):
            m = _BLOCK_COMMENT.match(text, pos)
            add("comment", m.group())
            pos = m.end()
            continue
        m = _QQUOTE.match(text, pos)
        if m:
            delim = m.group(1)
            closer = _Q_CLOSERS.get(delim, delim) + "'"
            end = text.find(closer, m.end())
            end = n if end < 0 else end + len(closer)
            add("string", text[pos:end])
            pos = end
            continue
        if ch == "'" or (ch in "nN" and text.startswith("'", pos + 1)):
            m = _STRING.match(text, pos)
            add("string", m.group())
            pos = m.end()
            continue
        if ch == '"':
            m = _QIDENT.match(text, pos)
            add("qident", m.group())
            pos = m.end()
            continue
        m = _NUMBER.match(text, pos)
        if m and (ch.isdigit() or ch == "."):
            add("number", m.group())
            pos = m.end()
            continue
        m = _WORD.match(text, pos)
        if m:
            add("word", m.group())
            pos = m.end()
            continue
        if ch == "(":
            m = _OUTER_JOIN.match(text, pos)
            if m:
                add("op", m.group())
                pos = m.end()
                continue
        for op in _MULTI_OPS:
            if text.startswith(op, pos):
                add("op", op)
                pos += len(op)
                break
        else:
            add("op", ch)
            pos += 1
    return tokens


def render(tokens: Iterable[Token]) -> str:
    return "".join(t.text for t in tokens)


def next_sig(tokens: Sequence[Token], i: int) -> Optional[int]:
    """Index of the first non-trivia token at or after ``i``."""
    while i < len(tokens):
        if not tokens[i].is_trivia:
            return i
        i += 1
    return None


def prev_sig(tokens: Sequence[Token], i: int) -> Optional[int]:
    """Index of the last non-trivia token strictly before ``i``."""
    i -= 1
    while i >= 0:
        if not tokens[i].is_trivia:
            return i
        i -= 1
    return None


def match_paren(tokens: Sequence[Token], i: int) -> Optional[int]:
    """Given ``tokens[i] == '('`` return the index of the matching ``')'``."""
    depth = 0
    for j in range(i, len(tokens)):
        t = tokens[j]
        if t.kind != "op":
            continue
        if t.text == "(":
            depth += 1
        elif t.text == ")":
            depth -= 1
            if depth == 0:
                return j
    return None


def split_top_level(tokens: Sequence[Token], sep: str = ",") -> List[List[Token]]:
    """Split a token list on ``sep`` at parenthesis depth 0."""
    parts: List[List[Token]] = [[]]
    depth = 0
    for t in tokens:
        if t.kind == "op":
            if t.text == "(":
                depth += 1
            elif t.text == ")":
                depth -= 1
            elif t.text == sep and depth == 0:
                parts.append([])
                continue
        parts[-1].append(t)
    if len(parts) == 1 and not any(not t.is_trivia for t in parts[0]):
        return []
    return parts


def strip_trivia(tokens: Sequence[Token]) -> List[Token]:
    """Remove leading and trailing whitespace/comments."""
    start, end = 0, len(tokens)
    while start < end and tokens[start].is_trivia:
        start += 1
    while end > start and tokens[end - 1].is_trivia:
        end -= 1
    return list(tokens[start:end])
