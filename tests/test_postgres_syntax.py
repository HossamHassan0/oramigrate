"""Every statement that converts without manual findings must be valid PostgreSQL.

Parsing uses pglast (the real PostgreSQL parser). If ORAMIGRATE_TEST_PG_URL is set,
the converted example schema is also executed against that database.
"""

import os
from pathlib import Path

import pytest

from oramigrate import Options, convert

EXAMPLES = sorted((Path(__file__).parent.parent / "examples").glob("*.sql"))
EXAMPLES = [p for p in EXAMPLES if not p.name.endswith(".pg.sql")]


def _clean_statements(path):
    result = convert(path.read_text(), Options(header=False, annotate=False))
    for s in result.statements:
        if s.source.kind != "sql" or any(i.severity == "manual" for i in s.issues):
            continue
        yield s


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_converted_examples_parse(path):
    pglast = pytest.importorskip("pglast")
    for s in _clean_statements(path):
        try:
            pglast.parse_sql(s.sql)
        except pglast.parser.ParseError as exc:  # pragma: no cover - failure path
            pytest.fail(f"{path.name}:{s.source.line}: {exc}\n{s.sql}")


@pytest.mark.skipif(not os.environ.get("ORAMIGRATE_TEST_PG_URL"), reason="set ORAMIGRATE_TEST_PG_URL to run")
def test_example_schema_runs_on_postgres():
    psycopg = pytest.importorskip("psycopg")
    path = Path(__file__).parent.parent / "examples" / "hr_schema.sql"
    with psycopg.connect(os.environ["ORAMIGRATE_TEST_PG_URL"], autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS hr CASCADE")
        conn.execute("CREATE SCHEMA hr")
        for s in _clean_statements(path):
            if s.type == "COMMIT":
                continue
            conn.execute(s.sql)
        conn.execute("DROP SCHEMA hr CASCADE")
