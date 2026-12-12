"""Rewrite Oracle functions and expressions into PostgreSQL equivalents."""

from __future__ import annotations

from typing import Callable, Dict, List, Optional

from .issues import IssueCollector
from .tokenizer import Token, match_paren, next_sig, prev_sig, render, split_top_level, strip_trivia, tokenize

__all__ = ["rewrite_expressions", "TRUNC_UNITS"]

TRUNC_UNITS = {
    "YYYY": "year",
    "YYY": "year",
    "YY": "year",
    "Y": "year",
    "YEAR": "year",
    "SYYYY": "year",
    "SYEAR": "year",
    "Q": "quarter",
    "MM": "month",
    "MON": "month",
    "MONTH": "month",
    "RM": "month",
    "IW": "week",
    "WW": "week",
    "DD": "day",
    "DDD": "day",
    "J": "day",
    "HH": "hour",
    "HH12": "hour",
    "HH24": "hour",
    "MI": "minute",
}
_DATE_HINTS = ("SYSDATE", "SYSTIMESTAMP", "CURRENT_DATE", "CURRENT_TIMESTAMP", "LOCALTIMESTAMP", "TO_DATE", "TO_TIMESTAMP")

Args = List[str]


def _txt(tokens: List[Token]) -> str:
    return render(strip_trivia(tokens))


def _is_null(arg: str) -> bool:
    return arg.strip().upper() == "NULL"


def _literal(arg: str) -> Optional[str]:
    a = arg.strip()
    if len(a) >= 2 and a[0] == "'" and a[-1] == "'":
        return a[1:-1].replace("''", "'")
    return None


def _decode(args: Args, issues: IssueCollector) -> Optional[str]:
    if len(args) < 3:
        return None
    expr, rest = args[0], args[1:]
    default = rest.pop() if len(rest) % 2 == 1 else None
    pairs = list(zip(rest[0::2], rest[1::2]))
    if any(_is_null(search) for search, _ in pairs):
        # DECODE matches NULL to NULL, so use a searched CASE.
        parts = []
        for search, result in pairs:
            cond = f"{expr} IS NULL" if _is_null(search) else f"{expr} = {search}"
            parts.append(f"WHEN {cond} THEN {result}")
        body = " ".join(parts)
    else:
        body = f"{expr} " + " ".join(f"WHEN {s} THEN {r}" for s, r in pairs)
    else_part = f" ELSE {default}" if default is not None else ""
    return f"CASE {body}{else_part} END"


def _nvl(args: Args, issues: IssueCollector) -> Optional[str]:
    if len(args) != 2:
        return None
    return f"COALESCE({args[0]}, {args[1]})"


def _nvl2(args: Args, issues: IssueCollector) -> Optional[str]:
    if len(args) != 3:
        return None
    return f"CASE WHEN {args[0]} IS NOT NULL THEN {args[1]} ELSE {args[2]} END"


def _sys_guid(args: Args, issues: IssueCollector) -> Optional[str]:
    if args:
        return None
    issues.info("sys-guid", "SYS_GUID() became gen_random_uuid() (PostgreSQL 13+); it returns uuid, not RAW(16).")
    return "gen_random_uuid()"


def _to_number(args: Args, issues: IssueCollector) -> Optional[str]:
    if len(args) == 1:
        return f"CAST({args[0]} AS numeric)"
    return None


def _to_date(args: Args, issues: IssueCollector) -> Optional[str]:
    if len(args) == 2:
        fmt = _literal(args[1])
        if fmt is not None and any(x in fmt.upper() for x in ("HH", "MI", "SS")):
            return f"to_timestamp({args[0]}, {args[1]})"
        if fmt is not None:
            issues.info("to-date", "PostgreSQL to_date() returns date (no time part); use to_timestamp() if you need the time.")
        return None
    if len(args) == 1:
        issues.warning("to-date-nls", "TO_DATE without a format depends on Oracle NLS settings; add an explicit format.")
    return None


def _instr(args: Args, issues: IssueCollector) -> Optional[str]:
    if len(args) == 2:
        return f"strpos({args[0]}, {args[1]})"
    issues.manual("instr", "INSTR with a start position or occurrence has no direct equivalent; rewrite it.")
    return None


def _add_months(args: Args, issues: IssueCollector) -> Optional[str]:
    if len(args) != 2:
        return None
    issues.info("add-months", "ADD_MONTHS became interval arithmetic; Oracle's last-day-of-month rule differs slightly.")
    return f"({args[0]} + ({args[1]}) * INTERVAL '1 month')"


def _lengthb(args: Args, issues: IssueCollector) -> Optional[str]:
    return f"octet_length({args[0]})" if len(args) == 1 else None


def _bitand(args: Args, issues: IssueCollector) -> Optional[str]:
    return f"({args[0]} & {args[1]})" if len(args) == 2 else None


def _regexp_like(args: Args, issues: IssueCollector) -> Optional[str]:
    if len(args) == 2:
        return f"({args[0]} ~ {args[1]})"
    if len(args) == 3:
        flags = _literal(args[2])
        if flags == "i":
            return f"({args[0]} ~* {args[1]})"
        if flags == "c":
            return f"({args[0]} ~ {args[1]})"
    return None


def _regexp_replace(args: Args, issues: IssueCollector) -> Optional[str]:
    if len(args) == 2:
        return f"regexp_replace({args[0]}, {args[1]}, '', 'g')"
    if len(args) == 3:
        # Oracle replaces every match by default; PostgreSQL only the first.
        return f"regexp_replace({args[0]}, {args[1]}, {args[2]}, 'g')"
    issues.warning("regexp-replace", "REGEXP_REPLACE with position/occurrence arguments needs a manual check.")
    return None


def _trunc(args: Args, issues: IssueCollector) -> Optional[str]:
    if len(args) == 2:
        unit = _literal(args[1])
        if unit is not None and unit.upper() in TRUNC_UNITS:
            return f"date_trunc('{TRUNC_UNITS[unit.upper()]}', {args[0]})"
        return None
    if len(args) == 1:
        if args[0].lstrip("( ").upper().startswith(_DATE_HINTS):
            return f"date_trunc('day', {args[0]})"
        issues.warning("trunc-date", "If TRUNC() is applied to a date here, use date_trunc('day', ...) in PostgreSQL.")
    return None


def _months_between(args: Args, issues: IssueCollector) -> Optional[str]:
    issues.manual("months-between", "MONTHS_BETWEEN has no direct equivalent; use age() or EXTRACT arithmetic.")
    return None


def _last_day(args: Args, issues: IssueCollector) -> Optional[str]:
    if len(args) != 1:
        return None
    return f"(date_trunc('month', {args[0]}) + INTERVAL '1 month - 1 day')"


CALLS: Dict[str, Callable[[Args, IssueCollector], Optional[str]]] = {
    "NVL": _nvl,
    "NVL2": _nvl2,
    "DECODE": _decode,
    "SYS_GUID": _sys_guid,
    "TO_NUMBER": _to_number,
    "TO_DATE": _to_date,
    "INSTR": _instr,
    "ADD_MONTHS": _add_months,
    "LENGTHB": _lengthb,
    "BITAND": _bitand,
    "REGEXP_LIKE": _regexp_like,
    "REGEXP_REPLACE": _regexp_replace,
    "TRUNC": _trunc,
    "MONTHS_BETWEEN": _months_between,
    "LAST_DAY": _last_day,
}

KEYWORDS = {
    "SYSDATE": "LOCALTIMESTAMP(0)",
    "SYSTIMESTAMP": "CURRENT_TIMESTAMP",
    "MINUS": "EXCEPT",
}


def _name_chain(tokens: List[Token], i: int) -> Optional[tuple]:
    """Read ``a.b.c`` starting at i (no trivia inside). Return (parts, end)."""
    parts: List[str] = []
    j = i
    while j < len(tokens) and tokens[j].kind in ("word", "qident"):
        parts.append(tokens[j].text)
        if j + 2 < len(tokens) and tokens[j + 1].text == "." and tokens[j + 2].kind in ("word", "qident"):
            j += 2
            continue
        return parts, j + 1
    return None


def _listagg(tokens: List[Token], i: int, open_idx: int, close: int, args: Args) -> Optional[tuple]:
    """LISTAGG(x, sep) WITHIN GROUP (ORDER BY ...) -> string_agg(x::text, sep ORDER BY ...)."""
    w = next_sig(tokens, close + 1)
    g = next_sig(tokens, w + 1) if w is not None else None
    p = next_sig(tokens, g + 1) if g is not None else None
    if w is None or g is None or p is None:
        return None
    if not (tokens[w].is_word("WITHIN") and tokens[g].is_word("GROUP") and tokens[p].text == "("):
        return None
    p_close = match_paren(tokens, p)
    if p_close is None:
        return None
    after = next_sig(tokens, p_close + 1)
    if after is not None and tokens[after].is_word("OVER"):
        return None
    order = _txt(tokens[p + 1 : p_close])
    sep = args[1] if len(args) > 1 else "''"
    return f"string_agg(({args[0]})::text, {sep} {order})", p_close + 1


def rewrite_expressions(tokens: List[Token], issues: IssueCollector) -> List[Token]:
    out: List[Token] = []
    i, n = 0, len(tokens)
    while i < n:
        t = tokens[i]
        if t.kind not in ("word", "qident"):
            out.append(t)
            i += 1
            continue

        p = prev_sig(tokens, i)
        after_dot = p is not None and tokens[p].text == "."

        # sequence.NEXTVAL / schema.sequence.CURRVAL
        if not after_dot:
            chain = _name_chain(tokens, i)
            if chain and len(chain[0]) >= 2 and chain[0][-1].upper() in ("NEXTVAL", "CURRVAL"):
                parts, end = chain
                fn = parts[-1].lower()
                name = ".".join(parts[:-1]).replace("'", "''")
                out.extend(tokenize(f"{fn}('{name}')"))
                i = end
                continue

        if t.kind != "word" or after_dot:
            out.append(t)
            i += 1
            continue

        u = t.upper
        j = next_sig(tokens, i + 1)
        nxt = tokens[j] if j is not None else None

        if u == "FROM" and nxt is not None and nxt.is_word("DUAL"):
            k = next_sig(tokens, j + 1)
            if k is None or tokens[k].text != ".":
                while out and out[-1].kind == "ws":
                    out.pop()
                i = j + 1
                continue

        if u in KEYWORDS and not (nxt is not None and nxt.text == "("):
            out.append(Token("word", KEYWORDS[u], t.line))
            i += 1
            continue

        if nxt is not None and nxt.text == "(" and (u in CALLS or u == "LISTAGG"):
            close = match_paren(tokens, j)
            if close is not None:
                inner = tokens[j + 1 : close]
                args = [render(strip_trivia(rewrite_expressions(a, issues))) for a in split_top_level(inner)]
                if u == "LISTAGG":
                    res = _listagg(tokens, i, j, close, args)
                    if res is not None:
                        text, end = res
                        out.extend(tokenize(text))
                        i = end
                        continue
                else:
                    replacement = CALLS[u](args, issues)
                    if replacement is not None:
                        out.extend(tokenize(replacement))
                        i = close + 1
                        continue
                # Not rewritten: keep the call but still rewrite its arguments.
                out.append(t)
                out.extend(tokens[i + 1 : j + 1])
                out.extend(rewrite_expressions(inner, issues))
                out.append(tokens[close])
                i = close + 1
                continue

        out.append(t)
        i += 1
    return out
