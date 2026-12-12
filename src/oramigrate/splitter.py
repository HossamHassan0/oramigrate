"""Split an Oracle script (SQL*Plus style) into statements."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List

from .tokenizer import Token, next_sig, render, tokenize

__all__ = ["Statement", "split_statements", "statement_type"]

SQLPLUS_COMMANDS = {
    "PROMPT",
    "SPOOL",
    "WHENEVER",
    "REM",
    "REMARK",
    "EXIT",
    "QUIT",
    "DEFINE",
    "UNDEFINE",
    "SHOW",
    "COLUMN",
    "TTITLE",
    "BTITLE",
    "BREAK",
    "COMPUTE",
    "PAUSE",
    "ACCEPT",
    "VARIABLE",
    "PRINT",
    "CONNECT",
    "CONN",
    "DISCONNECT",
    "EXEC",
    "EXECUTE",
    "DESC",
    "DESCRIBE",
    "CLEAR",
    "HOST",
    "STORE",
    "START",
}
SQLPLUS_SET_OPTIONS = {
    "DEFINE",
    "SERVEROUTPUT",
    "ECHO",
    "FEEDBACK",
    "VERIFY",
    "LINESIZE",
    "PAGESIZE",
    "HEADING",
    "TERMOUT",
    "TIMING",
    "SQLBLANKLINES",
    "TRIMSPOOL",
    "TRIMOUT",
    "LONG",
    "ESCAPE",
    "SCAN",
    "TAB",
    "WRAP",
    "COLSEP",
    "NEWPAGE",
    "NUMWIDTH",
    "AUTOCOMMIT",
    "AUTOTRACE",
    "SQLPROMPT",
    "TIME",
    "ARRAYSIZE",
    "CONCAT",
    "NULL",
    "NUMFORMAT",
    "MARKUP",
    "SQLTERMINATOR",
    "UNDERLINE",
}
PLSQL_OBJECTS = {"FUNCTION", "PROCEDURE", "PACKAGE", "TRIGGER", "TYPE", "LIBRARY", "JAVA"}
CREATE_MODIFIERS = {"OR", "REPLACE", "EDITIONABLE", "NONEDITIONABLE", "EDITIONING", "AND", "COMPILE", "RESOLVE", "NOFORCE", "FORCE"}


@dataclass
class Statement:
    tokens: List[Token]  # the statement body, without terminator
    kind: str  # sql | plsql | sqlplus | empty
    line: int
    leading: List[Token] = field(default_factory=list)  # comments/whitespace before it

    @property
    def text(self) -> str:
        return render(self.tokens)

    @property
    def type(self) -> str:
        return statement_type(self.tokens) if self.kind == "sql" else self.kind.upper()


def _words(tokens: List[Token], start: int = 0, limit: int = 8) -> List[str]:
    out: List[str] = []
    i = start
    while len(out) < limit:
        j = next_sig(tokens, i)
        if j is None:
            break
        t = tokens[j]
        out.append(t.upper if t.kind == "word" else t.text)
        i = j + 1
    return out


def statement_type(tokens: List[Token]) -> str:
    w = _words(tokens)
    if not w:
        return "EMPTY"
    head = w[0]
    if head == "CREATE":
        rest = [x for x in w[1:] if x not in CREATE_MODIFIERS]
        if rest[:2] == ["GLOBAL", "TEMPORARY"] or rest[:2] == ["PRIVATE", "TEMPORARY"]:
            return "CREATE TABLE"
        if rest and rest[0] in ("UNIQUE", "BITMAP"):
            rest = rest[1:]
        if rest[:2] == ["MATERIALIZED", "VIEW"]:
            return "CREATE MATERIALIZED VIEW"
        if rest and rest[0] == "PUBLIC":
            rest = rest[1:]
        if rest[:2] == ["DATABASE", "LINK"]:
            return "CREATE DATABASE LINK"
        if rest:
            return "CREATE " + rest[0]
        return "CREATE"
    if head in ("ALTER", "DROP") and len(w) > 1:
        return f"{head} {w[1]}"
    if head == "(":
        return "SELECT"
    return head


def _is_line_start(tokens: List[Token], i: int) -> bool:
    if i == 0:
        return True
    prev = tokens[i - 1]
    return prev.kind == "ws" and "\n" in prev.text


def _is_slash_line(tokens: List[Token], i: int) -> bool:
    t = tokens[i]
    if t.kind != "op" or t.text != "/" or not _is_line_start(tokens, i):
        return False
    if i + 1 >= len(tokens):
        return True
    nxt = tokens[i + 1]
    return nxt.kind == "ws" and ("\n" in nxt.text or i + 2 >= len(tokens))


def _is_sqlplus(tokens: List[Token], i: int) -> bool:
    t = tokens[i]
    if t.kind == "op" and t.text in ("@", "@@"):
        return True
    if t.kind != "word" or not _is_line_start(tokens, i):
        return False
    w = _words(tokens, i, 3)
    if w[0] == "SET":
        return len(w) > 1 and w[1] in SQLPLUS_SET_OPTIONS
    if w[0] == "START" and len(w) > 1 and w[1] == "WITH":
        return False
    if w[0] in ("EXEC", "EXECUTE") and len(w) > 1 and w[1] == "IMMEDIATE":
        return False
    return w[0] in SQLPLUS_COMMANDS


def _is_plsql(tokens: List[Token], i: int) -> bool:
    w = _words(tokens, i)
    if not w:
        return False
    if w[0] in ("DECLARE", "BEGIN"):
        return True
    if w[0] != "CREATE":
        return False
    rest = [x for x in w[1:] if x not in CREATE_MODIFIERS]
    return bool(rest) and rest[0] in PLSQL_OBJECTS


def split_statements(text: str) -> List[Statement]:
    tokens = tokenize(text)
    statements: List[Statement] = []
    pending: List[Token] = []
    i, n = 0, len(tokens)

    while i < n:
        t = tokens[i]
        if t.is_trivia:
            pending.append(t)
            i += 1
            continue
        if _is_slash_line(tokens, i):
            i += 1  # a stray "/" that re-runs the previous statement
            continue
        start_line = t.line
        if _is_sqlplus(tokens, i):
            j = i
            while j < n and not (tokens[j].kind == "ws" and "\n" in tokens[j].text):
                j += 1
            statements.append(Statement(tokens[i:j], "sqlplus", start_line, pending))
            pending, i = [], j
            continue
        if _is_plsql(tokens, i):
            j = i
            while j < n and not _is_slash_line(tokens, j):
                j += 1
            body = tokens[i:j]
            while body and body[-1].is_trivia:
                body.pop()
            statements.append(Statement(body, "plsql", start_line, pending))
            pending, i = [], j + 1
            continue
        j = i
        while j < n:
            tj = tokens[j]
            if tj.kind == "op" and tj.text == ";":
                break
            if _is_slash_line(tokens, j):
                break
            j += 1
        body = tokens[i:j]
        while body and body[-1].is_trivia:
            body.pop()
        statements.append(Statement(body, "sql", start_line, pending))
        pending, i = [], j + 1

    if pending:
        statements.append(Statement([], "empty", pending[0].line, pending))
    return statements
