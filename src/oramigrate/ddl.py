"""DDL rewrites: physical attributes, sequences, views, ALTER TABLE, and more."""

from __future__ import annotations

from typing import Callable, List, Optional, Sequence, Tuple

from .issues import IssueCollector
from .tokenizer import Token, match_paren, next_sig, prev_sig, render, split_top_level, strip_trivia, tokenize

__all__ = [
    "cleanup_table",
    "cleanup_index",
    "cleanup_sequence",
    "cleanup_view",
    "cleanup_mview",
    "rewrite_alter_table",
    "cleanup_drop",
    "cleanup_truncate",
]

BIGINT_MAX = 2**63 - 1
BIGINT_MIN = -(2**63)

# --------------------------------------------------------------------------
# Small matching helpers.  All return the index *after* the match, or None.
# --------------------------------------------------------------------------


def _words_at(tokens: Sequence[Token], i: int, words: Sequence[str]) -> Optional[int]:
    if not tokens[i].is_word(words[0]):
        return None
    pos = i + 1
    for w in words[1:]:
        j = next_sig(tokens, pos)
        if j is None or not tokens[j].is_word(w):
            return None
        pos = j + 1
    return pos


def _arg(tokens: Sequence[Token], pos: int, kind: str, stop: Sequence[str] = ()) -> Optional[int]:
    """Consume one argument after ``pos``. Optional kinds return ``pos`` when absent."""
    optional = kind.startswith("opt")
    base = kind[3:] if optional else kind
    j = next_sig(tokens, pos)
    tok = tokens[j] if j is not None else None
    ok_end: Optional[int] = None
    if tok is not None:
        if base == "number" and tok.kind == "number":
            ok_end = j + 1
        elif base == "number" and tok.kind == "op" and tok.text == "-":
            k = next_sig(tokens, j + 1)
            if k is not None and tokens[k].kind == "number":
                ok_end = k + 1
        elif base == "ident" and tok.kind in ("word", "qident") and tok.upper not in stop:
            ok_end = j + 1
            # allow schema.name
            if ok_end + 1 < len(tokens) and tokens[ok_end].text == "." and tokens[ok_end + 1].kind in ("word", "qident"):
                ok_end += 2
        elif base == "paren" and tok.kind == "op" and tok.text == "(":
            close = match_paren(tokens, j)
            ok_end = close + 1 if close is not None else None
        elif base == "word" and tok.kind == "word" and tok.upper not in stop:
            ok_end = j + 1
    if ok_end is not None:
        return ok_end
    return pos if optional else None


Rule = Tuple[Tuple[str, ...], Tuple[str, ...]]  # (keywords, argument kinds)

TABLE_RULES: List[Rule] = [
    (("ENABLE", "ROW", "MOVEMENT"), ()),
    (("DISABLE", "ROW", "MOVEMENT"), ()),
    (("SEGMENT", "CREATION"), ("word",)),
    (("ORGANIZATION", "HEAP"), ()),
    (("ROW", "STORE", "COMPRESS"), ("optword",)),
    (("COLUMN", "STORE", "COMPRESS"), ("optword", "optword", "optword")),
    (("COMPRESS", "FOR"), ("word", "optword")),
    (("COMPRESS",), ("optnumber",)),
    (("NOCOMPRESS",), ()),
    (("TABLESPACE",), ("ident",)),
    (("PCTFREE",), ("number",)),
    (("PCTUSED",), ("number",)),
    (("INITRANS",), ("number",)),
    (("MAXTRANS",), ("number",)),
    (("FREELISTS",), ("number",)),
    (("FREELIST", "GROUPS"), ("number",)),
    (("STORAGE",), ("paren",)),
    (("LOGGING",), ()),
    (("NOLOGGING",), ()),
    (("MONITORING",), ()),
    (("NOMONITORING",), ()),
    (("PARALLEL",), ("optnumber",)),
    (("NOPARALLEL",), ()),
    (("ROWDEPENDENCIES",), ()),
    (("NOROWDEPENDENCIES",), ()),
    (("NOCACHE",), ()),
    (("RESULT_CACHE",), ("paren",)),
    (("RELY",), ()),
    (("NORELY",), ()),
    (("NOVALIDATE",), ()),
    (("VALIDATE",), ()),
    (("ENABLE",), ()),
    (("COMPUTE", "STATISTICS"), ()),
    (("NOSORT",), ()),
    (("REVERSE",), ()),
    (("DROP", "ALL", "STORAGE"), ()),
    (("DROP", "STORAGE"), ()),
    (("REUSE", "STORAGE"), ()),
    (("FLASHBACK", "ARCHIVE"), ("optident",)),
    (("NO", "FLASHBACK", "ARCHIVE"), ()),
    (("INMEMORY",), ()),
    (("NO", "INMEMORY"), ()),
]
STOP_WORDS = {r[0][0] for r in TABLE_RULES} | {
    "DISABLE",
    "USING",
    "LOB",
    "CONSTRAINT",
    "PRIMARY",
    "UNIQUE",
    "CHECK",
    "FOREIGN",
    "NOT",
    "NULL",
    "DEFAULT",
}


def _match_rule(tokens: Sequence[Token], i: int, rules: Sequence[Rule]) -> Optional[int]:
    for words, args in rules:
        pos = _words_at(tokens, i, words)
        if pos is None:
            continue
        for kind in args:
            pos = _arg(tokens, pos, kind, STOP_WORDS)
            if pos is None:
                break
        if pos is not None:
            return pos
    return None


def _special_rules(tokens: Sequence[Token], i: int, issues: IssueCollector) -> Optional[int]:
    """Rules with more structure than keyword + arguments."""
    t = tokens[i]
    if t.is_word("LOB"):
        pos = _arg(tokens, i + 1, "paren")
        if pos is None:
            return None
        j = next_sig(tokens, pos)
        if j is None:
            return None
        pos2 = _words_at(tokens, j, ["STORE", "AS"])
        if pos2 is None:
            return None
        j = next_sig(tokens, pos2)
        if j is not None and tokens[j].is_word("SECUREFILE", "BASICFILE"):
            pos2 = j + 1
        pos2 = _arg(tokens, pos2, "optident", STOP_WORDS)
        pos2 = _arg(tokens, pos2, "optparen")
        return pos2
    if t.is_word("USING"):
        pos = _words_at(tokens, i, ["USING", "INDEX"])
        if pos is None:
            return None
        j = next_sig(tokens, pos)
        if j is not None and tokens[j].text == "(":
            issues.info("using-index", "USING INDEX (...) clause removed; PostgreSQL creates the index for the constraint.")
            return _arg(tokens, pos, "paren")
        end = _arg(tokens, pos, "optident", STOP_WORDS)
        if end != pos:
            issues.warning("using-index-name", "USING INDEX <name> removed; PostgreSQL creates its own index for the constraint.")
        return end
    if t.is_word("DISABLE"):
        nxt = next_sig(tokens, i + 1)
        if nxt is not None and tokens[nxt].is_word("ROW"):
            return None
        issues.warning(
            "disabled-constraint",
            "PostgreSQL has no disabled constraints; the DISABLE keyword was removed, so the constraint will be enforced.",
        )
        pos = i + 1
        j = next_sig(tokens, pos)
        if j is not None and tokens[j].is_word("NOVALIDATE", "VALIDATE"):
            pos = j + 1
        return pos
    return None


def _remove(tokens: List[Token], matcher: Callable[[List[Token], int], Optional[int]]) -> List[Token]:
    out: List[Token] = []
    removed = False
    i, n = 0, len(tokens)
    while i < n:
        t = tokens[i]
        if t.kind == "word":
            end = matcher(tokens, i)
            if end is not None and end > i:
                while out and out[-1].kind == "ws":
                    out.pop()
                i = end
                removed = True
                continue
        out.append(t)
        i += 1
    return _tidy(out) if removed else out


def _tidy(tokens: List[Token]) -> List[Token]:
    """Fix spacing left behind by removals: ws before ',' or ')' and missing ws."""
    out: List[Token] = []
    for t in tokens:
        if t.kind == "op" and t.text in (",", ")") and out and out[-1].kind == "ws" and "\n" not in out[-1].text:
            out.pop()
        if out and t.kind in ("word", "number", "qident", "string") and out[-1].kind in ("word", "number", "qident", "string"):
            out.append(Token("ws", " ", t.line))
        if out and t.kind == "op" and t.text == "(" and out[-1].kind == "op" and out[-1].text == ")":
            out.append(Token("ws", " ", t.line))
        out.append(t)
    return out


def _replace_words(tokens: List[Token], i: int, end: int, text: str) -> List[Token]:
    return list(tokens[:i]) + tokenize(text) + list(tokens[end:])


# --------------------------------------------------------------------------
# Sequences (also used for identity column options)
# --------------------------------------------------------------------------


def _sequence_matcher(issues: IssueCollector, in_table: bool):
    def match(tokens: List[Token], i: int) -> Optional[int]:
        t = tokens[i]
        u = t.upper
        if u in ("NOCACHE", "NOORDER", "NOKEEP", "KEEP", "NOSCALE", "NOSHARD", "NOEXTEND"):
            return i + 1
        if not in_table and u in ("ORDER", "SESSION", "GLOBAL"):
            return i + 1
        if u == "SCALE":
            pos = i + 1
            j = next_sig(tokens, pos)
            if j is not None and tokens[j].is_word("EXTEND", "NOEXTEND"):
                pos = j + 1
            return pos
        return None

    return match


def _sequence_rewrites(tokens: List[Token], issues: IssueCollector) -> List[Token]:
    out: List[Token] = []
    i, n = 0, len(tokens)
    while i < n:
        t = tokens[i]
        u = t.upper if t.kind == "word" else ""
        if u in ("NOCYCLE", "NOMAXVALUE", "NOMINVALUE"):
            out.extend(tokenize("NO " + u[2:]))
            i += 1
            continue
        if u in ("MAXVALUE", "MINVALUE"):
            j = next_sig(tokens, i + 1)
            neg = False
            k = j
            if j is not None and tokens[j].text == "-":
                neg = True
                k = next_sig(tokens, j + 1)
            if k is not None and tokens[k].kind == "number":
                try:
                    value = int(tokens[k].text)
                except ValueError:
                    value = None
                if value is not None:
                    value = -value if neg else value
                    if (u == "MAXVALUE" and value > BIGINT_MAX) or (u == "MINVALUE" and value < BIGINT_MIN):
                        issues.info("sequence-limit", f"{u} beyond the bigint range became NO {u}.")
                        out.extend(tokenize("NO " + u))
                        i = k + 1
                        continue
        if u == "CACHE":
            # Oracle CACHE n == PostgreSQL CACHE n, but a bare CACHE is a table option.
            j = next_sig(tokens, i + 1)
            if j is None or tokens[j].kind != "number":
                while out and out[-1].kind == "ws":
                    out.pop()
                i += 1
                continue
        out.append(t)
        i += 1
    return out


def cleanup_sequence(tokens: List[Token], issues: IssueCollector) -> List[Token]:
    tokens = _remove(tokens, _sequence_matcher(issues, in_table=False))
    return _sequence_rewrites(tokens, issues)


# --------------------------------------------------------------------------
# CREATE TABLE
# --------------------------------------------------------------------------


def _virtual_columns(tokens: List[Token], issues: IssueCollector) -> List[Token]:
    """``col [GENERATED ALWAYS] AS (expr) VIRTUAL`` -> ``GENERATED ALWAYS AS (expr) STORED``."""
    i = 0
    while i < len(tokens):
        t = tokens[i]
        is_as = t.is_word("AS")
        if is_as:
            p = prev_sig(tokens, i)
            q = next_sig(tokens, i + 1)
            if q is not None and tokens[q].text == "(":
                close = match_paren(tokens, q)
                if close is not None:
                    after = next_sig(tokens, close + 1)
                    generated = p is not None and tokens[p].is_word("ALWAYS")
                    virtual = after is not None and tokens[after].is_word("VIRTUAL")
                    stored = after is not None and tokens[after].is_word("STORED")
                    if (generated or virtual) and not stored:
                        start = i
                        if generated:
                            g = prev_sig(tokens, p)
                            start = g if g is not None and tokens[g].is_word("GENERATED") else p
                        end = after + 1 if virtual else close + 1
                        expr = render(tokens[q : close + 1])
                        # Oracle lets a virtual column omit its type; PostgreSQL does not.
                        name_idx = prev_sig(tokens, start)
                        before_name = prev_sig(tokens, name_idx) if name_idx is not None else None
                        type_part = ""
                        if before_name is not None and tokens[before_name].text in ("(", ","):
                            type_part = "numeric "
                            issues.warning(
                                "virtual-column-type", "Virtual column had no data type; 'numeric' was assumed. Set the right type."
                            )
                        tokens = _replace_words(tokens, start, end, f"{type_part}GENERATED ALWAYS AS {expr} STORED")
                        issues.info("virtual-column", "Virtual column became a STORED generated column (PostgreSQL 12+).")
                        i = start + 1
                        continue
        i += 1
    return tokens


_IDENTITY_OPTION_STOPS = {"NOT", "NULL", "PRIMARY", "CONSTRAINT", "UNIQUE", "CHECK", "REFERENCES", "DEFAULT"}
_INTEGER_TYPES = {"SMALLINT", "INTEGER", "INT", "BIGINT"}


def _identity(tokens: List[Token], issues: IssueCollector) -> List[Token]:
    """Oracle identity columns -> PostgreSQL identity columns.

    * ``GENERATED BY DEFAULT ON NULL`` loses ``ON NULL`` (no PostgreSQL equivalent)
    * bare sequence options after ``AS IDENTITY`` are wrapped in parentheses
    * the column type must be an integer type, so ``numeric`` becomes ``bigint``
    """
    i = 0
    while i < len(tokens):
        if tokens[i].kind != "word":
            i += 1
            continue
        end = _words_at(tokens, i, ["GENERATED", "BY", "DEFAULT", "ON", "NULL"])
        if end is not None:
            issues.warning(
                "identity-on-null", "ON NULL removed from identity column: PostgreSQL does not replace explicit NULLs with the next value."
            )
            tokens = _replace_words(tokens, i, end, "GENERATED BY DEFAULT")
            continue
        end = _words_at(tokens, i, ["AS", "IDENTITY"])
        if end is not None:
            # make sure the column type is an integer type
            g = prev_sig(tokens, i)
            while g is not None and tokens[g].is_word("GENERATED", "ALWAYS", "BY", "DEFAULT"):
                g = prev_sig(tokens, g)
            if g is not None and tokens[g].kind == "op" and tokens[g].text == ")":
                # numeric(10) etc.: find the type word before the parenthesis
                depth, k = 0, g
                while k >= 0:
                    if tokens[k].text == ")":
                        depth += 1
                    elif tokens[k].text == "(":
                        depth -= 1
                        if depth == 0:
                            break
                    k -= 1
                type_start = prev_sig(tokens, k)
                type_end = g + 1
            else:
                type_start, type_end = g, (g + 1 if g is not None else None)
            if type_start is not None and tokens[type_start].kind == "word" and tokens[type_start].upper not in _INTEGER_TYPES:
                if tokens[type_start].upper in ("NUMERIC", "NUMBER", "DECIMAL"):
                    issues.info("identity-type", "Identity column type changed to bigint (PostgreSQL identity columns must be integers).")
                    tokens = list(tokens[:type_start]) + [Token("word", "bigint", tokens[type_start].line)] + list(tokens[type_end:])
                    i = type_start + 1
                    continue
            # wrap bare options in parentheses
            j = next_sig(tokens, end)
            if j is not None and tokens[j].kind == "word" and tokens[j].upper not in _IDENTITY_OPTION_STOPS:
                k = j
                last = j
                while k < len(tokens):
                    t = tokens[k]
                    if t.kind == "op" and t.text in (",", ")"):
                        break
                    if t.kind == "word" and t.upper in _IDENTITY_OPTION_STOPS:
                        break
                    if not t.is_trivia:
                        last = k
                    k += 1
                opts = render(tokens[j : last + 1])
                tokens = list(tokens[:j]) + tokenize(f"({opts})") + list(tokens[last + 1 :])
                i = j + 1
                continue
        i += 1
    return tokens


def cleanup_table(tokens: List[Token], issues: IssueCollector) -> List[Token]:
    # GLOBAL TEMPORARY TABLE -> TEMPORARY TABLE
    head = next_sig(tokens, 0)
    if head is not None:
        g = next_sig(tokens, head + 1)
        if g is not None and tokens[g].is_word("GLOBAL"):
            tt = next_sig(tokens, g + 1)
            if tt is not None and tokens[tt].is_word("TEMPORARY"):
                issues.warning(
                    "global-temporary",
                    "Oracle global temporary tables are permanent definitions; PostgreSQL temporary tables exist per session. Create them at session start or use a regular table.",
                )
                tokens = list(tokens[:g]) + list(tokens[tt:])
                tokens = _drop_schema_after(
                    tokens, "TABLE", issues, "temp-table-schema", "temporary tables cannot be created in a named schema"
                )
        elif g is not None and tokens[g].is_word("PRIVATE"):
            issues.manual("private-temporary", "Oracle private temporary tables have no direct equivalent.")

    tokens = _virtual_columns(tokens, issues)
    tokens = _identity(tokens, issues)

    def matcher(toks: List[Token], i: int) -> Optional[int]:
        end = _special_rules(toks, i, issues)
        if end is not None:
            return end
        end = _match_rule(toks, i, TABLE_RULES)
        if end is not None:
            return end
        return _sequence_matcher(issues, in_table=True)(toks, i)

    tokens = _remove(tokens, matcher)
    tokens = _sequence_rewrites(tokens, issues)
    return tokens


# --------------------------------------------------------------------------
# CREATE INDEX
# --------------------------------------------------------------------------


def _drop_schema_after(tokens: List[Token], keyword: str, issues: IssueCollector, rule: str, why: str) -> List[Token]:
    """Remove ``schema.`` from the object name that follows ``keyword``."""
    for i, t in enumerate(tokens):
        if t.is_word(keyword):
            j = next_sig(tokens, i + 1)
            if j is not None and tokens[j].is_word("IF"):
                j = _words_at(tokens, j, ["IF", "NOT", "EXISTS"])
                j = next_sig(tokens, j) if j is not None else None
            if j is not None and j + 2 < len(tokens) and tokens[j + 1].text == "." and tokens[j + 2].kind in ("word", "qident"):
                issues.info(rule, f"Schema prefix '{tokens[j].text}.' removed: {why}.")
                return list(tokens[:j]) + list(tokens[j + 2 :])
            return tokens
    return tokens


def cleanup_index(tokens: List[Token], issues: IssueCollector) -> List[Token]:
    tokens = _drop_schema_after(tokens, "INDEX", issues, "index-schema", "PostgreSQL always creates an index in its table's schema")
    out: List[Token] = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t.is_word("BITMAP"):
            issues.info("bitmap-index", "BITMAP index created as a regular B-tree index; PostgreSQL builds bitmaps at query time.")
            j = next_sig(tokens, i + 1)
            i = j if j is not None else i + 1
            continue
        if t.is_word("ONLINE"):
            issues.info("online-index", "ONLINE removed; use CREATE INDEX CONCURRENTLY in PostgreSQL to avoid locking writes.")
            while out and out[-1].kind == "ws":
                out.pop()
            i += 1
            continue
        if t.is_word("LOCAL", "GLOBAL"):
            p = prev_sig(tokens, i)
            if p is not None and tokens[p].text == ")":
                issues.warning(
                    "partitioned-index",
                    f"{t.upper} partitioned index clause removed; PostgreSQL indexes on partitioned tables are always local.",
                )
                end = _arg(tokens, i + 1, "optparen")
                while out and out[-1].kind == "ws":
                    out.pop()
                i = end
                continue
        out.append(t)
        i += 1

    def matcher(toks: List[Token], i: int) -> Optional[int]:
        return _match_rule(toks, i, TABLE_RULES)

    return _remove(out, matcher)


# --------------------------------------------------------------------------
# Views
# --------------------------------------------------------------------------


def cleanup_view(tokens: List[Token], issues: IssueCollector) -> List[Token]:
    out: List[Token] = []
    i = 0
    seen_view = False
    while i < len(tokens):
        t = tokens[i]
        if not seen_view and t.is_word("FORCE", "NOFORCE", "EDITIONABLE", "NONEDITIONABLE", "EDITIONING"):
            if t.is_word("FORCE"):
                issues.info("force-view", "FORCE removed; PostgreSQL requires the underlying objects to exist when the view is created.")
            j = next_sig(tokens, i + 1)
            i = j if j is not None else i + 1
            continue
        if t.is_word("VIEW"):
            seen_view = True
        if t.is_word("WITH"):
            end = _words_at(tokens, i, ["WITH", "READ", "ONLY"])
            if end is not None:
                issues.warning("read-only-view", "WITH READ ONLY removed; revoke INSERT/UPDATE/DELETE on the view instead.")
                while out and out[-1].kind == "ws":
                    out.pop()
                i = end
                continue
            end = _words_at(tokens, i, ["WITH", "CHECK", "OPTION", "CONSTRAINT"])
            if end is not None:
                end = _arg(tokens, end, "ident")
                out.extend(tokenize("WITH CHECK OPTION"))
                i = end if end is not None else i + 1
                continue
        out.append(t)
        i += 1
    return out


def cleanup_mview(tokens: List[Token], issues: IssueCollector) -> List[Token]:
    """Keep ``CREATE MATERIALIZED VIEW name [(cols)] AS query``; drop Oracle options."""
    name_end = None
    for i, t in enumerate(tokens):
        if t.is_word("VIEW"):
            name_end = _arg(tokens, i + 1, "ident")
            break
    if name_end is None:
        return tokens
    j = next_sig(tokens, name_end)
    if j is not None and tokens[j].text == "(":
        name_end = match_paren(tokens, j) + 1
    depth = 0
    for k in range(name_end, len(tokens)):
        t = tokens[k]
        if t.text == "(":
            depth += 1
        elif t.text == ")":
            depth -= 1
        elif depth == 0 and t.is_word("AS"):
            removed = render(tokens[name_end:k]).strip()
            if removed:
                issues.warning(
                    "mview-refresh",
                    f"Materialized view options removed ({' '.join(removed.split())[:80]}). Schedule REFRESH MATERIALIZED VIEW yourself, e.g. with pg_cron.",
                )
            return list(tokens[:name_end]) + [Token("ws", " ")] + list(tokens[k:])
    return tokens


# --------------------------------------------------------------------------
# ALTER TABLE
# --------------------------------------------------------------------------

_CONSTRAINT_STARTS = ("CONSTRAINT", "PRIMARY", "UNIQUE", "FOREIGN", "CHECK")
_MODIFY_STOPS = ("DEFAULT", "NOT", "NULL", "CONSTRAINT", "PRIMARY", "UNIQUE", "CHECK", "REFERENCES", "VISIBLE", "INVISIBLE")


def _modify_item(item: List[Token], issues: IssueCollector) -> List[str]:
    item = strip_trivia(item)
    if not item:
        return []
    col = item[0].text
    rest = item[1:]
    sig = [(k, t) for k, t in enumerate(rest) if not t.is_trivia]
    stop_at = len(rest)
    for k, t in sig:
        if t.kind == "word" and t.upper in _MODIFY_STOPS:
            stop_at = k
            break
    type_text = render(strip_trivia(rest[:stop_at]))
    tail = strip_trivia(rest[stop_at:])
    clauses: List[str] = []
    if type_text:
        clauses.append(f"ALTER COLUMN {col} TYPE {type_text}")
    i = 0
    while i < len(tail):
        t = tail[i]
        if t.is_word("DEFAULT"):
            j = i + 1
            depth = 0
            while j < len(tail):
                tj = tail[j]
                if tj.text == "(":
                    depth += 1
                elif tj.text == ")":
                    depth -= 1
                elif depth == 0 and tj.kind == "word" and tj.upper in ("NOT", "NULL", "CONSTRAINT", "CHECK"):
                    break
                j += 1
            clauses.append(f"ALTER COLUMN {col} SET DEFAULT {render(strip_trivia(tail[i + 1 : j]))}")
            i = j
            continue
        if t.is_word("NOT"):
            j = next_sig(tail, i + 1)
            if j is not None and tail[j].is_word("NULL"):
                clauses.append(f"ALTER COLUMN {col} SET NOT NULL")
                i = j + 1
                continue
        if t.is_word("NULL"):
            clauses.append(f"ALTER COLUMN {col} DROP NOT NULL")
            i += 1
            continue
        if t.kind == "word" and t.upper in ("CONSTRAINT", "PRIMARY", "UNIQUE", "CHECK", "REFERENCES"):
            issues.manual("alter-modify-constraint", "Inline constraint in ALTER TABLE MODIFY; add it with ALTER TABLE ... ADD CONSTRAINT.")
            break
        if t.kind == "word" and t.upper in ("VISIBLE", "INVISIBLE"):
            issues.warning("invisible-column", "PostgreSQL has no invisible columns; VISIBLE/INVISIBLE removed.")
        i += 1
    return clauses


def rewrite_alter_table(tokens: List[Token], issues: IssueCollector) -> List[Token]:
    # ALTER TABLE <name> <action> ...
    a = next_sig(tokens, 0)
    b = next_sig(tokens, a + 1) if a is not None else None
    name_end = _arg(tokens, b + 1, "ident") if b is not None else None
    if name_end is None:
        return tokens
    act = next_sig(tokens, name_end)
    if act is None:
        return tokens
    action = tokens[act].upper
    prefix = render(tokens[:name_end])
    after = next_sig(tokens, act + 1)

    if action == "ADD" and after is not None and tokens[after].text == "(":
        close = match_paren(tokens, after)
        if close is None:
            return tokens
        items = [render(strip_trivia(x)) for x in split_top_level(tokens[after + 1 : close])]
        parts = []
        for item in items:
            first = item.split(None, 1)[0].upper() if item else ""
            parts.append(f"ADD {item}" if first in _CONSTRAINT_STARTS else f"ADD COLUMN {item}")
        tail = render(tokens[close + 1 :])
        return tokenize(prefix + " " + ", ".join(parts) + tail)

    if action == "MODIFY":
        if after is not None and tokens[after].is_word("CONSTRAINT"):
            issues.manual(
                "alter-modify-constraint", "ALTER TABLE ... MODIFY CONSTRAINT has no direct equivalent; drop and re-create the constraint."
            )
            return tokens
        if after is not None and tokens[after].text == "(":
            close = match_paren(tokens, after)
            if close is None:
                return tokens
            items = split_top_level(tokens[after + 1 : close])
        else:
            items = [list(tokens[act + 1 :])]
        clauses: List[str] = []
        for item in items:
            clauses.extend(_modify_item(item, issues))
        if not clauses:
            return tokens
        return tokenize(prefix + " " + ", ".join(clauses))

    if action == "DROP" and after is not None and tokens[after].text == "(":
        close = match_paren(tokens, after)
        if close is None:
            return tokens
        cols = [render(strip_trivia(x)) for x in split_top_level(tokens[after + 1 : close])]
        tail = render(tokens[close + 1 :])
        return tokenize(prefix + " " + ", ".join(f"DROP COLUMN {c}" for c in cols) + tail)

    return tokens


# --------------------------------------------------------------------------
# DROP / TRUNCATE
# --------------------------------------------------------------------------


def cleanup_drop(tokens: List[Token], issues: IssueCollector) -> List[Token]:
    out: List[Token] = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t.kind == "word":
            end = _words_at(tokens, i, ["CASCADE", "CONSTRAINTS"])
            if end is not None:
                out.extend(tokenize("CASCADE"))
                i = end
                continue
            if t.is_word("PURGE"):
                while out and out[-1].kind == "ws":
                    out.pop()
                i += 1
                continue
        out.append(t)
        i += 1
    return out


def cleanup_truncate(tokens: List[Token], issues: IssueCollector) -> List[Token]:
    rules: List[Rule] = [(("DROP", "ALL", "STORAGE"), ()), (("DROP", "STORAGE"), ()), (("REUSE", "STORAGE"), ())]
    return _remove(tokens, lambda toks, i: _match_rule(toks, i, rules))
