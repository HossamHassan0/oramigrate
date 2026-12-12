"""Compare row counts and content checksums between source and target tables.

The checksum is order-independent: every row is normalised to a canonical
byte string, hashed, and the hashes are summed modulo 2**64. Two tables with
the same multiset of rows get the same checksum, whatever order the database
returns them in, so no ORDER BY (and no collation mismatch) is involved.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import hashlib
import json
import re
import uuid
from dataclasses import asdict, dataclass
from typing import Any, Callable, Iterable, List, Optional, Sequence

__all__ = ["TableResult", "fingerprint", "compare_tables", "normalize_value", "target_name", "format_results"]

_IDENT = re.compile(r"^[A-Za-z_][\w$#]*(\.[A-Za-z_][\w$#]*)?$")
_MOD = 2**64


@dataclass
class TableResult:
    source_table: str
    target_table: str
    source_rows: Optional[int] = None
    target_rows: Optional[int] = None
    source_checksum: Optional[str] = None
    target_checksum: Optional[str] = None
    error: Optional[str] = None

    @property
    def status(self) -> str:
        if self.error:
            return "error"
        if self.source_rows != self.target_rows:
            return "count_mismatch"
        if self.source_checksum != self.target_checksum:
            return "data_mismatch"
        return "ok"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["status"] = self.status
        return d


def _check_ident(name: str) -> str:
    if not _IDENT.match(name):
        raise ValueError(f"invalid table name: {name!r}")
    return name


def target_name(source: str, target_schema: Optional[str] = None) -> str:
    """HR.EMPLOYEES -> hr.employees (or <target_schema>.employees)."""
    _check_ident(source)
    parts = source.lower().split(".")
    if target_schema:
        _check_ident(target_schema)
        return f"{target_schema.lower()}.{parts[-1]}"
    return ".".join(parts)


def normalize_value(v: Any, rstrip: bool = False) -> bytes:
    """Canonical bytes for a value, so Oracle and PostgreSQL drivers agree."""
    if v is None:
        return b"\x00"
    if isinstance(v, bool):
        return b"b1" if v else b"b0"
    if isinstance(v, int):
        return b"n" + str(v).encode()
    if isinstance(v, float):
        if v != v:
            return b"nNaN"
        v = decimal.Decimal(format(v, ".15g"))
    if isinstance(v, decimal.Decimal):
        if not v.is_finite():
            return b"n" + str(v).encode()
        if v == v.to_integral_value():
            return b"n" + str(int(v)).encode()
        return b"n" + format(v.normalize(), "f").encode()
    if isinstance(v, _dt.datetime):
        if v.tzinfo is not None:
            v = v.astimezone(_dt.timezone.utc).replace(tzinfo=None)
        return b"t" + v.isoformat(sep=" ").encode()
    if isinstance(v, _dt.date):
        return b"t" + _dt.datetime(v.year, v.month, v.day).isoformat(sep=" ").encode()
    if isinstance(v, _dt.time):
        return b"h" + v.isoformat().encode()
    if isinstance(v, _dt.timedelta):
        return b"i" + str(v.total_seconds()).encode()
    if isinstance(v, uuid.UUID):
        return b"x" + v.hex.encode()
    if isinstance(v, (bytes, bytearray, memoryview)):
        return b"x" + bytes(v).hex().encode()
    if isinstance(v, str):
        return b"s" + (v.rstrip(" ") if rstrip else v).encode("utf-8")
    if hasattr(v, "read"):  # LOB object
        return normalize_value(v.read(), rstrip)
    return b"o" + str(v).encode("utf-8")


def _row_hash(row: Sequence[Any], rstrip: bool) -> int:
    h = hashlib.blake2b(digest_size=8)
    for v in row:
        b = normalize_value(v, rstrip)
        h.update(len(b).to_bytes(4, "big"))
        h.update(b)
    return int.from_bytes(h.digest(), "big")


def _columns(conn, table: str) -> List[str]:
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT * FROM {table} WHERE 1 = 0")
        return [d[0] for d in cur.description]
    finally:
        cur.close()


def fingerprint(
    conn, table: str, columns: Optional[Sequence[str]] = None, checksum: bool = True, rstrip: bool = False, batch_size: int = 10_000
) -> tuple:
    """Return (row_count, checksum_hex_or_None) for a table."""
    _check_ident(table)
    cur = conn.cursor()
    try:
        if not checksum:
            cur.execute(f"SELECT COUNT(*) FROM {table}")
            return int(cur.fetchone()[0]), None
        cols = ", ".join(_check_ident(c) for c in columns) if columns else "*"
        try:
            cur.arraysize = batch_size
        except AttributeError:
            pass
        cur.execute(f"SELECT {cols} FROM {table}")
        count, total = 0, 0
        while True:
            rows = cur.fetchmany(batch_size)
            if not rows:
                break
            for row in rows:
                count += 1
                total = (total + _row_hash(row, rstrip)) % _MOD
        return count, f"{total:016x}"
    finally:
        cur.close()


def compare_tables(
    source_conn,
    target_conn,
    tables: Iterable[str],
    checksum: bool = True,
    target_schema: Optional[str] = None,
    rstrip: bool = False,
    progress: Optional[Callable[[TableResult], None]] = None,
) -> List[TableResult]:
    results: List[TableResult] = []
    for src in tables:
        src = src.strip()
        if not src:
            continue
        res = TableResult(src, "")
        try:
            res.target_table = target_name(src, target_schema)
            cols = None
            if checksum:
                src_cols = _columns(source_conn, src)
                cols = [c.lower() for c in src_cols]
                res.source_rows, res.source_checksum = fingerprint(source_conn, src, src_cols, True, rstrip)
            else:
                res.source_rows, _ = fingerprint(source_conn, src, checksum=False)
            res.target_rows, res.target_checksum = fingerprint(target_conn, res.target_table, cols, checksum, rstrip)
        except Exception as exc:  # report, keep going with the other tables
            res.error = f"{type(exc).__name__}: {exc}".strip()
            for conn in (source_conn, target_conn):
                try:
                    conn.rollback()
                except Exception:
                    pass
        results.append(res)
        if progress:
            progress(res)
    return results


def format_results(results: Sequence[TableResult], fmt: str = "text") -> str:
    if fmt == "json":
        return json.dumps([r.to_dict() for r in results], indent=2)
    rows = [("TABLE", "SOURCE ROWS", "TARGET ROWS", "CHECKSUM", "STATUS")]
    for r in results:
        if r.error:
            rows.append((r.source_table, "-", "-", "-", f"ERROR {r.error}"))
            continue
        same = "-" if r.source_checksum is None else ("match" if r.source_checksum == r.target_checksum else "DIFF")
        rows.append((r.source_table, str(r.source_rows), str(r.target_rows), same, r.status.upper()))
    widths = [max(len(row[i]) for row in rows) for i in range(4)]
    lines = ["  ".join(row[i].ljust(widths[i]) for i in range(4)) + "  " + row[4] for row in rows]
    ok = sum(1 for r in results if r.status == "ok")
    lines.append("")
    lines.append(f"{ok}/{len(results)} tables match.")
    return "\n".join(lines) + "\n"
