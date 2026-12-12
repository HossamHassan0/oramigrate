"""Convert Oracle SQL scripts to PostgreSQL."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, List

from . import __version__
from .datatypes import convert_types
from .ddl import (
    cleanup_drop,
    cleanup_index,
    cleanup_mview,
    cleanup_sequence,
    cleanup_table,
    cleanup_truncate,
    cleanup_view,
    rewrite_alter_table,
)
from .expressions import rewrite_expressions
from .issues import Issue, IssueCollector
from .queries import PG_RESERVED, convert_rownum, normalize_identifiers, normalize_strings, query_start
from .splitter import Statement, split_statements
from .tokenizer import Token, match_paren, next_sig, prev_sig, render, split_top_level

__all__ = ["convert", "ConvertedStatement", "ConversionResult", "Options"]

UNSUPPORTED_STATEMENTS = {
    "CREATE SYNONYM": "Synonyms do not exist in PostgreSQL; use views, search_path, or schema-qualified names.",
    "CREATE DATABASE LINK": "Database links do not exist in PostgreSQL; use the postgres_fdw or oracle_fdw extension.",
    "CREATE DIRECTORY": "Directory objects do not exist in PostgreSQL; use server-side file paths or file_fdw.",
    "CREATE CLUSTER": "Table clusters do not exist in PostgreSQL.",
    "CREATE PROFILE": "Profiles do not exist in PostgreSQL; set role options instead.",
    "CREATE TABLESPACE": "Tablespaces work differently in PostgreSQL (CREATE TABLESPACE name LOCATION 'dir').",
    "ANALYZE": "Use ANALYZE table_name in PostgreSQL; Oracle ANALYZE options do not apply.",
    "PURGE": "PostgreSQL has no recycle bin.",
    "FLASHBACK": "PostgreSQL has no flashback; use backups or point-in-time recovery.",
}
DDL_TYPES = {"CREATE TABLE", "ALTER TABLE"}
_CONSTRAINT_WORDS = {"CONSTRAINT", "PRIMARY", "UNIQUE", "FOREIGN", "CHECK", "SUPPLEMENTAL", "PERIOD"}


@dataclass
class Options:
    annotate: bool = True
    lowercase_identifiers: bool = True
    header: bool = True


@dataclass
class ConvertedStatement:
    source: Statement
    sql: str
    issues: List[Issue] = field(default_factory=list)

    @property
    def type(self) -> str:
        return self.source.type


@dataclass
class ConversionResult:
    statements: List[ConvertedStatement]
    options: Options

    @property
    def issues(self) -> List[Issue]:
        return [i for s in self.statements for i in s.issues]

    @property
    def sql(self) -> str:
        parts: List[str] = []
        if self.options.header:
            parts.append(
                f"-- Converted from Oracle to PostgreSQL by oramigrate {__version__}.\n"
                "-- Review every line marked 'oramigrate:' before running this script.\n"
            )
        for s in self.statements:
            parts.append(render(s.source.leading))
            notes = [i for i in s.issues if i.severity != "info"] if self.options.annotate else []
            if notes:
                if parts and not parts[-1].endswith("\n") and parts[-1] != "":
                    parts.append("\n")
                for i in notes:
                    parts.append(f"-- oramigrate: [{i.severity.upper()}] {i.rule}: {i.message}\n")
            parts.append(s.sql)
        text = "".join(parts)
        return text if text.endswith("\n") else text + "\n"


def _comment_out(text: str) -> str:
    return "\n".join("-- " + line if line.strip() else "--" for line in text.splitlines())


def _quote_reserved_columns(tokens: List[Token], issues: IssueCollector) -> List[Token]:
    """Quote column names in CREATE TABLE that are reserved words in PostgreSQL."""
    for i, t in enumerate(tokens):
        if t.text == "(" and t.kind == "op":
            close = match_paren(tokens, i)
            if close is None:
                return tokens
            items = split_top_level(tokens[i + 1 : close])
            new_inner: List[Token] = []
            changed = False
            for n, item in enumerate(items):
                j = next_sig(item, 0)
                if j is not None and item[j].kind == "word" and item[j].upper in PG_RESERVED and item[j].upper not in _CONSTRAINT_WORDS:
                    issues.warning(
                        "reserved-column",
                        f"Column '{item[j].text}' is a reserved word in PostgreSQL and was quoted as \"{item[j].text.lower()}\".",
                    )
                    item = list(item[:j]) + [Token("qident", '"' + item[j].text.lower() + '"', item[j].line)] + list(item[j + 1 :])
                    changed = True
                if n:
                    new_inner.append(Token("op", ","))
                new_inner.extend(item)
            if not changed:
                return tokens
            return list(tokens[: i + 1]) + new_inner + list(tokens[close:])
    return tokens


def _residual_checks(tokens: List[Token], stype: str, issues: IssueCollector) -> None:
    """Flag Oracle constructs that are still present after conversion."""
    for i, t in enumerate(tokens):
        if t.kind == "comment" and t.text.startswith("/*+"):
            issues.info("optimizer-hint", "Oracle optimizer hints are ignored by PostgreSQL (look at pg_hint_plan if you need them).")
        elif t.kind == "string" and t.text == "''":
            issues.warning("empty-string", "Oracle treats '' as NULL; PostgreSQL does not. Check comparisons and NVL/COALESCE logic.")
        elif t.kind == "op" and t.text.replace(" ", "") == "(+)":
            issues.manual("outer-join", "Oracle (+) outer join syntax: rewrite as ANSI LEFT/RIGHT JOIN.")
        elif t.kind == "op" and t.text == "@":
            p = prev_sig(tokens, i)
            if p is not None and tokens[p].kind in ("word", "qident") and i > 0 and not tokens[i - 1].is_trivia:
                issues.manual(
                    "database-link", "Remote object through a database link (@dblink): use postgres_fdw/oracle_fdw foreign tables."
                )
        elif t.kind == "op" and t.text == "&":
            n = next_sig(tokens, i + 1)
            if n is not None and tokens[n].kind == "word" and i + 1 < len(tokens) and not tokens[i + 1].is_trivia:
                issues.warning("substitution-variable", "SQL*Plus substitution variable (&name) found; replace it (psql uses :name).")
        elif t.kind == "word":
            u = t.upper
            p = prev_sig(tokens, i)
            if p is not None and tokens[p].text == ".":
                continue
            nx = next_sig(tokens, i + 1)
            nxt = tokens[nx] if nx is not None else None
            if u == "ROWNUM":
                issues.manual("rownum", "ROWNUM has no equivalent; use LIMIT or row_number() OVER (...).")
            elif u == "CONNECT" and nxt is not None and nxt.is_word("BY"):
                issues.manual("connect-by", "Hierarchical query (CONNECT BY / PRIOR / LEVEL): rewrite with WITH RECURSIVE.")
            elif u in ("SYS_CONNECT_BY_PATH", "CONNECT_BY_ROOT", "CONNECT_BY_ISLEAF"):
                issues.manual("connect-by", "Hierarchical query (CONNECT BY / PRIOR / LEVEL): rewrite with WITH RECURSIVE.")
            elif u.startswith(("DBMS_", "UTL_", "APEX_", "OWA_", "HTP")) and nxt is not None and nxt.text == ".":
                issues.manual("oracle-package", f"Oracle package {u} has no PostgreSQL equivalent; replace the call.")
            elif u == "ROWID":
                issues.warning("rowid", "ROWID does not exist in PostgreSQL (ctid is not stable); use the primary key.")
            elif u in ("PIVOT", "UNPIVOT") and nxt is not None and nxt.text == "(":
                issues.manual("pivot", f"{u} is not supported; use conditional aggregation (FILTER) or the tablefunc crosstab().")
            elif u in ("WM_CONCAT",) and nxt is not None and nxt.text == "(":
                issues.manual("wm-concat", "WM_CONCAT is undocumented in Oracle; use string_agg().")
            elif u in ("SYS_CONTEXT", "USERENV") and nxt is not None and nxt.text == "(":
                issues.manual("sys-context", f"{u}() has no direct equivalent; use current_user, current_setting() or inet_client_addr().")
            elif u == "NEXT_DAY" and nxt is not None and nxt.text == "(":
                issues.manual("next-day", "NEXT_DAY has no direct equivalent; compute it with EXTRACT(dow ...).")
            elif u == "KEEP" and nxt is not None and nxt.text == "(":
                issues.manual(
                    "keep-dense-rank", "KEEP (DENSE_RANK FIRST/LAST ...) is not supported; rewrite with window functions or DISTINCT ON."
                )
            elif u == "PARTITION" and stype == "CREATE TABLE" and nxt is not None and nxt.is_word("BY"):
                issues.manual(
                    "partitioning",
                    "Partition clauses differ: create the parent with PARTITION BY and each partition with CREATE TABLE ... PARTITION OF.",
                )
            elif u == "RETURNING" and stype in ("INSERT", "UPDATE", "DELETE"):
                issues.warning("returning-into", "RETURNING ... INTO is PL/SQL; plain SQL in PostgreSQL returns the rows instead.")
            elif "#" in t.text:
                issues.warning("hash-identifier", f"Identifier '{t.text}' contains '#', which PostgreSQL does not allow unquoted.")
    if stype == "MERGE":
        issues.warning("merge", "MERGE is supported from PostgreSQL 15; Oracle's DELETE WHERE and error logging clauses are not.")
    if stype == "INSERT":
        w = next_sig(tokens, 0)
        w2 = next_sig(tokens, w + 1) if w is not None else None
        if w2 is not None and tokens[w2].is_word("ALL", "FIRST"):
            issues.manual("insert-all", "Multi-table INSERT ALL/FIRST: split into separate INSERT statements or use a CTE.")


def _alter_session(tokens: List[Token], issues: IssueCollector) -> str:
    sig = [t for t in tokens if not t.is_trivia]
    if len(sig) >= 6 and sig[2].is_word("SET") and sig[3].is_word("CURRENT_SCHEMA") and sig[4].text == "=":
        return f"SET search_path TO {sig[5].text.lower()};"
    issues.info("alter-session", "ALTER SESSION has no direct equivalent; the statement was commented out.")
    return _comment_out(render(tokens) + ";")


def convert_statement(stmt: Statement, options: Options) -> ConvertedStatement:
    try:
        return _convert_statement(stmt, options)
    except Exception as exc:  # never lose a statement because of a converter bug
        issues = IssueCollector(stmt.line, stmt.type)
        issues.manual(
            "internal-error", f"oramigrate could not convert this statement ({type(exc).__name__}); it is left unchanged. Please report it."
        )
        return ConvertedStatement(stmt, render(stmt.tokens) + ";", issues.items)


def _convert_statement(stmt: Statement, options: Options) -> ConvertedStatement:
    stype = stmt.type
    issues = IssueCollector(stmt.line, stype)

    if stmt.kind == "empty":
        return ConvertedStatement(stmt, "", [])
    if stmt.kind == "sqlplus":
        return ConvertedStatement(stmt, _comment_out(stmt.text), [])
    if stmt.kind == "plsql":
        issues.manual(
            "plsql",
            "PL/SQL block not converted. Rewrite it in PL/pgSQL (packages become schemas, %ROWTYPE and exceptions work differently).",
        )
        return ConvertedStatement(stmt, _comment_out(stmt.text + "\n/"), issues.items)

    tokens = list(stmt.tokens)
    tokens = normalize_strings(tokens)
    if options.lowercase_identifiers:
        tokens = normalize_identifiers(tokens)

    if stype in UNSUPPORTED_STATEMENTS:
        issues.manual(stype.lower().replace(" ", "-"), UNSUPPORTED_STATEMENTS[stype])
        return ConvertedStatement(stmt, _comment_out(render(tokens) + ";"), issues.items)
    if stype == "ALTER SESSION":
        return ConvertedStatement(stmt, _alter_session(tokens, issues), issues.items)

    tokens = rewrite_expressions(tokens, issues)
    tokens = convert_types(tokens, issues, ddl=stype in DDL_TYPES)

    if stype == "CREATE TABLE":
        tokens = cleanup_table(tokens, issues)
        tokens = _quote_reserved_columns(tokens, issues)
    elif stype == "CREATE INDEX":
        tokens = cleanup_index(tokens, issues)
    elif stype in ("CREATE SEQUENCE", "ALTER SEQUENCE"):
        tokens = cleanup_sequence(tokens, issues)
    elif stype == "CREATE VIEW":
        tokens = cleanup_view(tokens, issues)
    elif stype == "CREATE MATERIALIZED VIEW":
        tokens = cleanup_mview(tokens, issues)
    elif stype == "ALTER TABLE":
        sig = [t for t in tokens if not t.is_trivia]
        a_idx = 5 if len(sig) > 4 and sig[3].text == "." else 3
        action = sig[a_idx].upper if len(sig) > a_idx else ""
        if action in ("ENABLE", "DISABLE"):
            issues.manual(
                "alter-enable-disable",
                "PostgreSQL cannot enable/disable constraints; drop and re-create them (or ALTER TABLE ... DISABLE TRIGGER for triggers).",
            )
        elif action in ("MOVE", "SHRINK", "ALLOCATE", "DEALLOCATE", "COMPRESS", "NOCOMPRESS"):
            issues.manual("alter-storage", f"ALTER TABLE ... {action} is an Oracle storage operation with no PostgreSQL equivalent.")
        elif action != "VALIDATE":
            tokens = cleanup_table(tokens, issues)
            tokens = rewrite_alter_table(tokens, issues)
    elif stype.startswith("DROP "):
        tokens = cleanup_drop(tokens, issues)
    elif stype == "TRUNCATE":
        tokens = cleanup_truncate(tokens, issues)

    qs = query_start(tokens)
    if qs is not None:
        tokens = convert_rownum(tokens, issues, qs)

    _residual_checks(tokens, stype, issues)
    sql = render(tokens).rstrip()
    return ConvertedStatement(stmt, sql + ";", issues.items)


def convert(text: str, options: Options | None = None, **kwargs) -> ConversionResult:
    """Convert an Oracle SQL script. Keyword arguments override ``Options`` fields."""
    options = options or Options(**kwargs)
    statements = [convert_statement(s, options) for s in split_statements(text)]
    return ConversionResult(statements, options)


def convert_files(paths: Iterable[str], options: Options) -> List[ConversionResult]:
    results = []
    for path in paths:
        with open(path, encoding="utf-8") as fh:
            results.append(convert(fh.read(), options))
    return results
