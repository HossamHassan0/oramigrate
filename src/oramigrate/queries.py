"""Query-level rewrites: ROWNUM, identifiers, q-quoted strings."""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

from .issues import IssueCollector
from .tokenizer import Token, tokenize

__all__ = [
    "PG_RESERVED",
    "normalize_strings",
    "normalize_identifiers",
    "convert_rownum",
    "query_start",
]

PG_RESERVED = {
    "ALL",
    "ANALYSE",
    "ANALYZE",
    "AND",
    "ANY",
    "ARRAY",
    "AS",
    "ASC",
    "ASYMMETRIC",
    "AUTHORIZATION",
    "BINARY",
    "BOTH",
    "CASE",
    "CAST",
    "CHECK",
    "COLLATE",
    "COLLATION",
    "COLUMN",
    "CONCURRENTLY",
    "CONSTRAINT",
    "CREATE",
    "CROSS",
    "CURRENT_CATALOG",
    "CURRENT_DATE",
    "CURRENT_ROLE",
    "CURRENT_SCHEMA",
    "CURRENT_TIME",
    "CURRENT_TIMESTAMP",
    "CURRENT_USER",
    "DEFAULT",
    "DEFERRABLE",
    "DESC",
    "DISTINCT",
    "DO",
    "ELSE",
    "END",
    "EXCEPT",
    "FALSE",
    "FETCH",
    "FOR",
    "FOREIGN",
    "FREEZE",
    "FROM",
    "FULL",
    "GRANT",
    "GROUP",
    "HAVING",
    "ILIKE",
    "IN",
    "INITIALLY",
    "INNER",
    "INTERSECT",
    "INTO",
    "IS",
    "ISNULL",
    "JOIN",
    "LATERAL",
    "LEADING",
    "LEFT",
    "LIKE",
    "LIMIT",
    "LOCALTIME",
    "LOCALTIMESTAMP",
    "NATURAL",
    "NOT",
    "NOTNULL",
    "NULL",
    "OFFSET",
    "ON",
    "ONLY",
    "OR",
    "ORDER",
    "OUTER",
    "OVERLAPS",
    "PLACING",
    "PRIMARY",
    "REFERENCES",
    "RETURNING",
    "RIGHT",
    "SELECT",
    "SESSION_USER",
    "SIMILAR",
    "SOME",
    "SYMMETRIC",
    "TABLE",
    "TABLESAMPLE",
    "THEN",
    "TO",
    "TRAILING",
    "TRUE",
    "UNION",
    "UNIQUE",
    "USER",
    "USING",
    "VARIADIC",
    "VERBOSE",
    "WHEN",
    "WHERE",
    "WINDOW",
    "WITH",
}

_PLAIN_IDENT = re.compile(r"^[a-z_][a-z0-9_$]*$")
_Q_CLOSERS = {"[": "]", "{": "}", "(": ")", "<": ">"}


def normalize_strings(tokens: List[Token]) -> List[Token]:
    """Rewrite Oracle q'[...]' strings as standard quoted strings."""
    out: List[Token] = []
    for t in tokens:
        if t.kind == "string":
            text = t.text
            prefix = ""
            if text[:1] in "nN" and text[1:2] in "qQ":
                prefix, text = "N", text[1:]
            if text[:1] in "qQ" and text[1:2] == "'":
                body = text[3:-2]
                t = Token("string", prefix + "'" + body.replace("'", "''") + "'", t.line)
        out.append(t)
    return out


def normalize_identifiers(tokens: List[Token]) -> List[Token]:
    """Turn Oracle-style "UPPER_CASE" quoted identifiers into PostgreSQL lower case."""
    out: List[Token] = []
    for t in tokens:
        if t.kind == "qident":
            inner = t.text[1:-1]
            if inner and inner == inner.upper() and any(c.isalpha() for c in inner):
                low = inner.lower()
                if _PLAIN_IDENT.match(low) and low.upper() not in PG_RESERVED:
                    t = Token("word", low, t.line)
                else:
                    t = Token("qident", '"' + low + '"', t.line)
        out.append(t)
    return out


def _depth0(tokens: List[Token], start: int, end: int) -> List[int]:
    """Indices of significant tokens at paren depth 0 within [start, end)."""
    idx: List[int] = []
    depth = 0
    for i in range(start, end):
        t = tokens[i]
        if t.is_trivia:
            continue
        if t.text == "(" and t.kind == "op":
            if depth == 0:
                idx.append(i)
            depth += 1
            continue
        if t.text == ")" and t.kind == "op":
            depth -= 1
            continue
        if depth == 0:
            idx.append(i)
    return idx


def query_start(tokens: List[Token]) -> Optional[int]:
    """Index of the top-level SELECT/WITH that starts the main query, if any."""
    for i in _depth0(tokens, 0, len(tokens)):
        if tokens[i].is_word("SELECT", "WITH"):
            return i
    return None


def _rownum_limit(cond: List[Token]) -> Optional[int]:
    sig = [t for t in cond if not t.is_trivia]
    if len(sig) != 3:
        return None
    a, op, b = sig
    if b.is_word("ROWNUM") and a.kind == "number":
        a, b = b, a
        op = Token("op", {"<": ">", ">": "<", "<=": ">=", ">=": "<=", "=": "="}.get(op.text, "?"))
    if not (a.is_word("ROWNUM") and b.kind == "number" and b.text.isdigit()):
        return None
    n = int(b.text)
    if op.text == "<=":
        return n
    if op.text == "<":
        return n - 1
    if op.text == "=" and n == 1:
        return 1
    return None


def convert_rownum(tokens: List[Token], issues: IssueCollector, start: int = 0) -> List[Token]:
    """``WHERE ... AND ROWNUM <= n`` at the top level of a query -> ``LIMIT n``."""
    end = len(tokens)
    top = _depth0(tokens, start, end)
    words = {tokens[i].upper for i in top if tokens[i].kind == "word"}
    if "ROWNUM" not in words:
        return tokens
    if words & {"UNION", "INTERSECT", "EXCEPT", "MINUS", "CONNECT"}:
        return tokens
    where = next((i for i in top if tokens[i].is_word("WHERE")), None)
    if where is None:
        return tokens
    clause_end = end
    for i in top:
        if i > where and tokens[i].is_word("GROUP", "ORDER", "HAVING", "FOR", "FETCH", "OFFSET", "LIMIT", "WINDOW"):
            clause_end = i
            break
    in_where = [i for i in top if where < i < clause_end]
    if any(tokens[i].is_word("OR") for i in in_where):
        return tokens

    # Split the WHERE clause into AND-ed conditions: list of (first, last) token ranges.
    ands = [i for i in in_where if tokens[i].is_word("AND")]
    bounds: List[Tuple[int, int]] = []
    prev = where + 1
    for a in ands:
        bounds.append((prev, a))
        prev = a + 1
    bounds.append((prev, clause_end))

    for k, (s, e) in enumerate(bounds):
        limit = _rownum_limit(tokens[s:e])
        if limit is None:
            continue
        if any(tokens[i].is_word("ORDER") for i in top if i > where):
            issues.manual(
                "rownum-order-by",
                "ROWNUM is applied before ORDER BY in Oracle; check whether you want LIMIT (after sorting) and rewrite it.",
            )
            return tokens
        if len(bounds) == 1:
            cut_from, cut_to = where, clause_end
        elif k == 0:
            cut_from, cut_to = s, ands[0] + 1
        else:
            cut_from, cut_to = ands[k - 1], e
        new = list(tokens[:cut_from]) + list(tokens[cut_to:])
        while new and new[-1].is_trivia:
            new.pop()
        # Strip whitespace left at the cut point.
        if cut_from < len(new) and new[cut_from].kind == "ws" and cut_from > 0 and new[cut_from - 1].kind == "ws":
            del new[cut_from]
        for_idx = None
        for i in _depth0(new, start, len(new)):
            if new[i].is_word("FOR"):
                for_idx = i
                break
        if for_idx is not None:
            new = new[:for_idx] + tokenize(f"LIMIT {limit} ") + new[for_idx:]
        else:
            new = new + tokenize(f" LIMIT {limit}")
        issues.info("rownum-limit", f"ROWNUM condition converted to LIMIT {limit}.")
        return new
    return tokens
