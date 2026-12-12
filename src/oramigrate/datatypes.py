"""Oracle -> PostgreSQL data type mapping."""

from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

from .issues import IssueCollector
from .tokenizer import Token, match_paren, next_sig, prev_sig, render, split_top_level

__all__ = ["map_number", "convert_types", "TYPE_TABLE"]

# Human-readable summary, used by `oramigrate types` and the docs.
TYPE_TABLE: List[Tuple[str, str]] = [
    ("NUMBER(p) / NUMBER(p,0), p <= 4", "smallint"),
    ("NUMBER(p) / NUMBER(p,0), p <= 9", "integer"),
    ("NUMBER(p) / NUMBER(p,0), p <= 18", "bigint"),
    ("NUMBER(p) / NUMBER(p,0), p > 18", "numeric(p)"),
    ("NUMBER(p,s), s > 0", "numeric(p,s)"),
    ("NUMBER(*,s)", "numeric(38,s)"),
    ("NUMBER", "numeric"),
    ("FLOAT / FLOAT(p > 24) / BINARY_DOUBLE", "double precision"),
    ("FLOAT(p <= 24) / BINARY_FLOAT", "real"),
    ("VARCHAR2(n [BYTE|CHAR]) / NVARCHAR2(n) / VARCHAR(n)", "varchar(n)"),
    ("CHAR(n [BYTE|CHAR]) / NCHAR(n)", "char(n)"),
    ("CLOB / NCLOB / LONG", "text"),
    ("BLOB / RAW(n) / LONG RAW", "bytea"),
    ("DATE", "timestamp(0)"),
    ("TIMESTAMP(n)", "timestamp(n)"),
    ("TIMESTAMP(n) WITH [LOCAL] TIME ZONE", "timestamptz(n)"),
    ("INTERVAL YEAR(n) TO MONTH", "interval year to month"),
    ("INTERVAL DAY(n) TO SECOND(m)", "interval day to second(m)"),
    ("XMLTYPE", "xml"),
    ("ROWID / UROWID", "text"),
    ("SDO_GEOMETRY", "geometry (PostGIS)"),
    ("BFILE", "not converted"),
]

_BIGINT_DIGITS = 18


def map_number(precision: Optional[str], scale: Optional[str]) -> str:
    """Map an Oracle NUMBER(precision, scale) declaration to PostgreSQL."""
    if precision is None:
        return "numeric"
    if precision == "*":
        precision = "38"
    p = int(precision)
    s = int(scale) if scale is not None else 0
    if s < 0:
        # NUMBER(p,-s) rounds to the left of the decimal point; still integral.
        p = p - s
        s = 0
    if s == 0:
        if p <= 4:
            return "smallint"
        if p <= 9:
            return "integer"
        if p <= _BIGINT_DIGITS:
            return "bigint"
        return f"numeric({p})"
    return f"numeric({p},{s})"


def _paren_args(tokens: Sequence[Token], i: int) -> Tuple[Optional[List[str]], int]:
    """If a '(' follows position ``i`` return its arguments and the index after ')'."""
    j = next_sig(tokens, i)
    if j is None or tokens[j].text != "(":
        return None, i
    close = match_paren(tokens, j)
    if close is None:
        return None, i
    args = [render(a).strip() for a in split_top_level(tokens[j + 1 : close])]
    return args, close + 1


def _seq_words(tokens: Sequence[Token], i: int, words: Sequence[str]) -> Optional[int]:
    """Match a sequence of keywords starting at or after ``i``; return index after it."""
    for w in words:
        j = next_sig(tokens, i)
        if j is None or not tokens[j].is_word(w):
            return None
        i = j + 1
    return i


def _default_is_uuid(tokens: Sequence[Token], i: int) -> bool:
    """True if the rest of this column definition calls gen_random_uuid()."""
    depth = 0
    for t in tokens[i:]:
        if t.text == "(":
            depth += 1
        elif t.text == ")":
            if depth == 0:
                return False
            depth -= 1
        elif t.text == "," and depth == 0:
            return False
        elif t.kind == "word" and t.upper in ("GEN_RANDOM_UUID", "SYS_GUID"):
            return True
    return False


def _length(arg: str) -> str:
    # VARCHAR2(100 BYTE) / VARCHAR2(100 CHAR) -> 100
    parts = arg.split()
    return parts[0] if parts else arg


def _is_int(text: str) -> bool:
    return text.lstrip("-").isdigit()


def _convert_one(tokens: Sequence[Token], i: int, issues: IssueCollector) -> Optional[Tuple[str, int]]:
    """Try to convert the type starting at tokens[i]. Return (pg_type, next_index)."""
    t = tokens[i]
    u = t.upper
    nxt = next_sig(tokens, i + 1)
    nxt_tok = tokens[nxt] if nxt is not None else None

    if u == "NUMBER":
        args, end = _paren_args(tokens, i + 1)
        if args is None:
            issues.info("number-unconstrained", "NUMBER without precision mapped to numeric; consider a narrower type for performance.")
            return "numeric", i + 1
        precision = args[0] if args else None
        scale = args[1] if len(args) > 1 else None
        if len(args) > 2 or not all(_is_int(x) for x in (precision, scale) if x is not None and x != "*"):
            return None
        return map_number(precision, scale), end

    if u == "FLOAT":
        args, end = _paren_args(tokens, i + 1)
        if args and _is_int(args[0]):
            # Oracle FLOAT precision is in binary digits.
            return ("real" if int(args[0]) <= 24 else "double precision"), end
        return "double precision", i + 1

    if u == "BINARY_FLOAT":
        return "real", i + 1
    if u == "BINARY_DOUBLE":
        return "double precision", i + 1

    if u in ("VARCHAR2", "NVARCHAR2", "VARCHAR"):
        args, end = _paren_args(tokens, i + 1)
        if args:
            if len(args[0].split()) > 1 and args[0].split()[1].upper() == "BYTE":
                issues.info("varchar-byte", "VARCHAR2(n BYTE) became varchar(n); PostgreSQL lengths are in characters, not bytes.")
            return f"varchar({_length(args[0])})", end
        return "varchar", i + 1

    if u in ("CHAR", "NCHAR"):
        if nxt_tok is not None and nxt_tok.is_word("VARYING"):
            return None
        args, end = _paren_args(tokens, i + 1)
        if args:
            return f"char({_length(args[0])})", end
        return "char(1)", i + 1

    if u in ("CLOB", "NCLOB"):
        return "text", i + 1

    if u == "LONG":
        after = _seq_words(tokens, i + 1, ["RAW"])
        if after is not None:
            issues.warning("long-type", "LONG RAW is deprecated in Oracle; mapped to bytea.")
            return "bytea", after
        issues.warning("long-type", "LONG is deprecated in Oracle; mapped to text.")
        return "text", i + 1

    if u == "BLOB":
        return "bytea", i + 1
    if u == "RAW":
        args, end = _paren_args(tokens, i + 1)
        if args and args[0] == "16":
            if _default_is_uuid(tokens, end):
                issues.info("raw16-uuid", "RAW(16) DEFAULT SYS_GUID() became uuid DEFAULT gen_random_uuid().")
                return "uuid", end
            issues.info("raw16", "RAW(16) mapped to bytea; if it stores GUIDs consider the uuid type.")
        return "bytea", end if args is not None else i + 1

    if u == "DATE":
        if nxt_tok is not None and nxt_tok.kind == "string":
            return None  # DATE '2024-01-01' literal works in PostgreSQL
        issues.info("date-type", "Oracle DATE stores a time part; mapped to timestamp(0).")
        return "timestamp(0)", i + 1

    if u == "TIMESTAMP":
        if nxt_tok is not None and nxt_tok.kind == "string":
            return None
        args, end = _paren_args(tokens, i + 1)
        if args is None:
            end = i + 1
        precision = f"({args[0]})" if args else ""
        tz_end = _seq_words(tokens, end, ["WITH", "LOCAL", "TIME", "ZONE"])
        if tz_end is not None:
            issues.info("timestamp-ltz", "TIMESTAMP WITH LOCAL TIME ZONE mapped to timestamptz.")
            return f"timestamptz{precision}", tz_end
        tz_end = _seq_words(tokens, end, ["WITH", "TIME", "ZONE"])
        if tz_end is not None:
            issues.info("timestamp-tz", "PostgreSQL timestamptz stores UTC and does not keep the original time zone name.")
            return f"timestamptz{precision}", tz_end
        return f"timestamp{precision}", end

    if u == "INTERVAL":
        if nxt_tok is not None and nxt_tok.kind == "string":
            return None
        end = _seq_words(tokens, i + 1, ["YEAR"])
        if end is not None:
            _, end2 = _paren_args(tokens, end)
            to_end = _seq_words(tokens, end2, ["TO", "MONTH"])
            if to_end is not None:
                return "interval year to month", to_end
            return None
        end = _seq_words(tokens, i + 1, ["DAY"])
        if end is not None:
            _, end2 = _paren_args(tokens, end)
            to_end = _seq_words(tokens, end2, ["TO", "SECOND"])
            if to_end is not None:
                sargs, final = _paren_args(tokens, to_end)
                if sargs:
                    return f"interval day to second({sargs[0]})", final
                return "interval day to second", to_end
        return None

    if u == "XMLTYPE":
        return "xml", i + 1
    if u in ("ROWID", "UROWID"):
        _, end = _paren_args(tokens, i + 1)
        issues.warning("rowid-type", "ROWID/UROWID column mapped to text; physical row ids do not carry over.")
        return "text", end
    if u in ("SDO_GEOMETRY", "MDSYS.SDO_GEOMETRY"):
        issues.warning("spatial", "SDO_GEOMETRY mapped to geometry; requires the PostGIS extension and a data conversion.")
        return "geometry", i + 1
    if u == "BFILE":
        issues.manual("bfile", "BFILE points to files outside the database; there is no PostgreSQL equivalent.")
        return None
    return None


def convert_types(tokens: List[Token], issues: IssueCollector, ddl: bool) -> List[Token]:
    """Replace Oracle types with PostgreSQL types.

    In DDL statements every type keyword is converted. In other statements only
    types inside ``CAST(... AS type)`` are touched, so column names are safe.
    """
    out: List[Token] = []
    stack: List[str] = []  # name of the function that opened each paren
    i, n = 0, len(tokens)
    while i < n:
        t = tokens[i]
        if t.kind == "op" and t.text == "(":
            p = prev_sig(tokens, i)
            stack.append(tokens[p].upper if p is not None and tokens[p].kind == "word" else "")
        elif t.kind == "op" and t.text == ")" and stack:
            stack.pop()
        elif t.kind == "word":
            p = prev_sig(tokens, i)
            nx = next_sig(tokens, i + 1)
            dotted = (p is not None and tokens[p].text == ".") or (nx is not None and tokens[nx].text == ".")
            in_cast = bool(stack) and stack[-1] == "CAST" and p is not None and tokens[p].is_word("AS")
            if not dotted and (ddl or in_cast):
                res = _convert_one(tokens, i, issues)
                if res is not None:
                    pg_type, end = res
                    out.append(Token("word", pg_type, t.line))
                    i = end
                    continue
        out.append(t)
        i += 1
    return out
