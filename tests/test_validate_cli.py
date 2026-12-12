import datetime as dt
import decimal
import json
import sqlite3
import uuid

import pytest

from oramigrate.cli import main
from oramigrate.connections import connect
from oramigrate.validate import compare_tables, normalize_value, target_name


def test_normalize_numbers_agree_across_drivers():
    assert normalize_value(5) == normalize_value(decimal.Decimal("5.00")) == normalize_value(5.0)
    assert normalize_value(decimal.Decimal("1.10")) == normalize_value(1.1)
    assert normalize_value(None) != normalize_value("")


def test_normalize_dates_and_bytes():
    assert normalize_value(dt.date(2024, 1, 2)) == normalize_value(dt.datetime(2024, 1, 2))
    u = uuid.uuid4()
    assert normalize_value(u) == normalize_value(u.bytes)
    aware = dt.datetime(2024, 1, 1, 12, tzinfo=dt.timezone(dt.timedelta(hours=2)))
    assert normalize_value(aware) == normalize_value(dt.datetime(2024, 1, 1, 10))


def test_target_name():
    assert target_name("HR.EMPLOYEES") == "hr.employees"
    assert target_name("HR.EMPLOYEES", "public") == "public.employees"
    with pytest.raises(ValueError):
        target_name("x; DROP TABLE y")


def _db(rows):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE emp (id INTEGER, name TEXT, salary REAL)")
    conn.executemany("INSERT INTO emp VALUES (?, ?, ?)", rows)
    return conn


ROWS = [(1, "Ali", 1000.5), (2, "Mona", 2000.0), (3, None, None)]


def test_compare_identical_tables_in_any_order():
    res = compare_tables(_db(ROWS), _db(list(reversed(ROWS))), ["EMP"])
    assert res[0].status == "ok"
    assert res[0].source_rows == 3


def test_compare_detects_changed_value():
    changed = ROWS[:2] + [(3, "Omar", None)]
    assert compare_tables(_db(ROWS), _db(changed), ["emp"])[0].status == "data_mismatch"


def test_compare_detects_missing_row():
    assert compare_tables(_db(ROWS), _db(ROWS[:2]), ["emp"])[0].status == "count_mismatch"


def test_compare_reports_errors_and_continues():
    res = compare_tables(_db(ROWS), _db(ROWS), ["missing", "emp"])
    assert [r.status for r in res] == ["error", "ok"]


def test_count_only():
    res = compare_tables(_db(ROWS), _db(ROWS), ["emp"], checksum=False)
    assert res[0].status == "ok" and res[0].source_checksum is None


def test_sqlite_url(tmp_path):
    path = tmp_path / "x.db"
    conn = connect(f"sqlite:///{path}")
    conn.execute("CREATE TABLE a (x INTEGER)")
    conn.commit()
    assert path.exists()


# --- CLI ---------------------------------------------------------------------------


def test_cli_convert(tmp_path, capsys):
    src = tmp_path / "in.sql"
    src.write_text("CREATE TABLE t (a NUMBER(5), b VARCHAR2(10));\nSELECT NVL(a, 0) FROM t;\n")
    out = tmp_path / "out.sql"
    assert main(["convert", str(src), "-o", str(out), "-q"]) == 0
    text = out.read_text()
    assert "a integer" in text and "COALESCE(a, 0)" in text


def test_cli_convert_strict(tmp_path):
    src = tmp_path / "in.sql"
    src.write_text("SELECT * FROM a, b WHERE a.id = b.id(+);\n")
    assert main(["convert", str(src), "-o", str(tmp_path / "o.sql"), "--strict", "-q"]) == 2


def test_cli_convert_output_dir(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.sql").write_text("SELECT SYSDATE FROM dual;")
    (tmp_path / "src" / "b.sql").write_text("SELECT 1 FROM dual;")
    assert main(["convert", str(tmp_path / "src"), "-d", str(tmp_path / "out"), "-q"]) == 0
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["a.pg.sql", "b.pg.sql"]


def test_cli_analyze_json(tmp_path, capsys):
    src = tmp_path / "in.sql"
    src.write_text("CREATE TABLE t (a NUMBER);\nSELECT * FROM t CONNECT BY PRIOR a = b;\n")
    assert main(["analyze", str(src), "-f", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["statements"] == 2
    assert data["severity"]["manual"] == 1
    assert data["converted_automatically"] == 0.5


def test_cli_analyze_markdown(tmp_path, capsys):
    src = tmp_path / "in.sql"
    src.write_text("SELECT 1 FROM dual;")
    assert main(["analyze", str(src), "-f", "markdown"]) == 0
    assert "| Statements | 1 |" in capsys.readouterr().out


def test_cli_validate_sqlite(tmp_path, capsys):
    for name, rows in (("s.db", ROWS), ("t.db", ROWS)):
        conn = sqlite3.connect(tmp_path / name)
        conn.execute("CREATE TABLE emp (id INTEGER, name TEXT, salary REAL)")
        conn.executemany("INSERT INTO emp VALUES (?, ?, ?)", rows)
        conn.commit()
        conn.close()
    code = main(
        ["validate", "--source", f"sqlite:///{tmp_path}/s.db", "--target", f"sqlite:///{tmp_path}/t.db", "--tables", "EMP", "-f", "json"]
    )
    assert code == 0
    assert json.loads(capsys.readouterr().out)[0]["status"] == "ok"


def test_cli_types(capsys):
    assert main(["types"]) == 0
    assert "timestamp(0)" in capsys.readouterr().out
