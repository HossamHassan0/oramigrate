import pytest

from oramigrate import Options, convert
from oramigrate.datatypes import map_number
from oramigrate.splitter import split_statements
from oramigrate.tokenizer import render, tokenize


def sql(text, **kw):
    """Convert and return SQL without the header and review comments."""
    kw.setdefault("annotate", False)
    return convert(text, Options(header=False, **kw)).sql.strip()


def rules(text):
    return {i.rule for i in convert(text).issues}


# --- tokenizer & splitter -------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "SELECT 'it''s' AS x, q'[a'b]' FROM dual -- c\n/* block */;",
        'CREATE TABLE "T" ("A#" NUMBER(5,2));',
        "SELECT a.b(+), :bind, &sub, 1.5e-3, n'x' FROM t@link;",
        "unterminated 'string",
    ],
)
def test_tokenizer_is_lossless(text):
    assert render(tokenize(text)) == text


def test_splitter_handles_plsql_and_sqlplus():
    script = """SET DEFINE OFF
PROMPT hi
CREATE TABLE t (a NUMBER);
CREATE OR REPLACE PROCEDURE p IS
BEGIN
  NULL;
END;
/
SELECT 1 FROM dual
/
"""
    kinds = [s.kind for s in split_statements(script) if s.kind != "empty"]
    assert kinds == ["sqlplus", "sqlplus", "sql", "plsql", "sql"]


def test_set_transaction_is_sql_not_sqlplus():
    assert split_statements("SET TRANSACTION READ ONLY;")[0].kind == "sql"


# --- data types -------------------------------------------------------------


@pytest.mark.parametrize(
    "p,s,expected",
    [
        (None, None, "numeric"),
        ("4", None, "smallint"),
        ("9", "0", "integer"),
        ("18", None, "bigint"),
        ("19", None, "numeric(19)"),
        ("10", "2", "numeric(10,2)"),
        ("*", "2", "numeric(38,2)"),
        ("5", "-2", "integer"),
    ],
)
def test_map_number(p, s, expected):
    assert map_number(p, s) == expected


def test_column_types():
    out = sql(
        "CREATE TABLE t (a VARCHAR2(10 BYTE), b NVARCHAR2(5), c CHAR(2 CHAR), d CLOB, e BLOB, f DATE,"
        " g TIMESTAMP(3) WITH TIME ZONE, h BINARY_DOUBLE, i RAW(8), j LONG, k XMLTYPE,"
        " l INTERVAL DAY(2) TO SECOND(6), m FLOAT(10), n TIMESTAMP WITH LOCAL TIME ZONE);"
    )
    for expected in [
        "a varchar(10)",
        "b varchar(5)",
        "c char(2)",
        "d text",
        "e bytea",
        "f timestamp(0)",
        "g timestamptz(3)",
        "h double precision",
        "i bytea",
        "j text",
        "k xml",
        "l interval day to second(6)",
        "m real",
        "n timestamptz",
    ]:
        assert expected in out


def test_types_only_in_cast_outside_ddl():
    out = sql("SELECT CAST(x AS NUMBER(10)), CAST(y AS DATE) FROM t;")
    assert "CAST(x AS bigint)" in out and "CAST(y AS timestamp(0))" in out


def test_date_literal_kept():
    assert "DATE '2024-01-01'" in sql("CREATE TABLE t (d DATE DEFAULT DATE '2024-01-01');")


def test_raw16_with_sys_guid_becomes_uuid():
    assert "id uuid DEFAULT gen_random_uuid()" in sql("CREATE TABLE t (id RAW(16) DEFAULT SYS_GUID());")


# --- expressions --------------------------------------------------------------


@pytest.mark.parametrize(
    "oracle,postgres",
    [
        ("NVL(a, 0)", "COALESCE(a, 0)"),
        ("NVL2(a, 1, 2)", "CASE WHEN a IS NOT NULL THEN 1 ELSE 2 END"),
        ("DECODE(x, 1, 'one', 2, 'two')", "CASE x WHEN 1 THEN 'one' WHEN 2 THEN 'two' END"),
        ("DECODE(x, 1, 'one', 'other')", "CASE x WHEN 1 THEN 'one' ELSE 'other' END"),
        ("DECODE(x, NULL, 'none', 'some')", "CASE WHEN x IS NULL THEN 'none' ELSE 'some' END"),
        ("NVL(NVL(a, b), c)", "COALESCE(COALESCE(a, b), c)"),
        ("SYSDATE", "LOCALTIMESTAMP(0)"),
        ("SYSTIMESTAMP", "CURRENT_TIMESTAMP"),
        ("TO_NUMBER(s)", "CAST(s AS numeric)"),
        ("INSTR(s, 'x')", "strpos(s, 'x')"),
        ("TRUNC(SYSDATE)", "date_trunc('day', LOCALTIMESTAMP(0))"),
        ("TRUNC(d, 'MM')", "date_trunc('month', d)"),
        ("TRUNC(n, 2)", "TRUNC(n, 2)"),
        ("REGEXP_REPLACE(s, 'a', 'b')", "regexp_replace(s, 'a', 'b', 'g')"),
        ("BITAND(a, 4)", "(a & 4)"),
        ("LENGTHB(s)", "octet_length(s)"),
        ("TO_DATE(s, 'YYYY-MM-DD HH24:MI:SS')", "to_timestamp(s, 'YYYY-MM-DD HH24:MI:SS')"),
        ("seq.NEXTVAL", "nextval('seq')"),
        ("hr.seq.CURRVAL", "currval('hr.seq')"),
    ],
)
def test_expressions(oracle, postgres):
    assert f"SELECT {postgres}" in sql(f"SELECT {oracle} FROM t;")


def test_from_dual_removed():
    assert sql("SELECT SYSDATE FROM DUAL;") == "SELECT LOCALTIMESTAMP(0);"


def test_minus_becomes_except():
    assert "EXCEPT" in sql("SELECT a FROM t MINUS SELECT a FROM u;")


def test_listagg():
    out = sql("SELECT LISTAGG(name, ',') WITHIN GROUP (ORDER BY name) FROM t;")
    assert "string_agg((name)::text, ',' ORDER BY name)" in out


def test_q_strings():
    assert "'it''s'" in sql("SELECT q'[it's]' FROM t;")


def test_strings_are_never_rewritten():
    assert "'NVL(SYSDATE)'" in sql("SELECT 'NVL(SYSDATE)' FROM t;")


# --- identifiers ----------------------------------------------------------------


def test_quoted_uppercase_identifiers_lowered():
    assert sql('SELECT "EMP_ID", "MixedCase", "ORDER" FROM "HR"."EMP";') == 'SELECT emp_id, "MixedCase", "order" FROM hr.emp;'


def test_keep_case_option():
    assert '"EMP_ID"' in sql('SELECT "EMP_ID" FROM t;', lowercase_identifiers=False)


def test_reserved_column_name_quoted():
    out = convert("CREATE TABLE t (id NUMBER, limit NUMBER(3));")
    assert '"limit" smallint' in out.sql
    assert "reserved-column" in {i.rule for i in out.issues}


# --- DDL ------------------------------------------------------------------------


def test_physical_attributes_removed():
    out = sql(
        """CREATE TABLE t (id NUMBER(9) NOT NULL ENABLE,
  CONSTRAINT t_pk PRIMARY KEY (id) USING INDEX PCTFREE 10 TABLESPACE idx ENABLE)
SEGMENT CREATION IMMEDIATE PCTFREE 10 PCTUSED 40 INITRANS 1 MAXTRANS 255 NOCOMPRESS LOGGING
STORAGE(INITIAL 65536 NEXT 1048576) TABLESPACE users PARALLEL 4 NOMONITORING;"""
    )
    assert out == "CREATE TABLE t (id integer NOT NULL,\n  CONSTRAINT t_pk PRIMARY KEY (id));"


def test_lob_clause_removed():
    out = sql("CREATE TABLE t (c CLOB) LOB (c) STORE AS SECUREFILE c_seg (TABLESPACE u ENABLE STORAGE IN ROW);")
    assert out == "CREATE TABLE t (c text);"


def test_identity_column():
    out = sql("CREATE TABLE t (id NUMBER GENERATED BY DEFAULT ON NULL AS IDENTITY START WITH 1 NOCACHE NOT NULL);")
    assert out == "CREATE TABLE t (id bigint GENERATED BY DEFAULT AS IDENTITY (START WITH 1) NOT NULL);"


def test_virtual_column():
    out = sql("CREATE TABLE t (a NUMBER(5), b NUMBER(6) AS (a * 2) VIRTUAL);")
    assert "b integer GENERATED ALWAYS AS (a * 2) STORED" in out


def test_global_temporary_table():
    out = sql("CREATE GLOBAL TEMPORARY TABLE hr.tmp (a NUMBER(2)) ON COMMIT DELETE ROWS;")
    assert out.endswith("CREATE TEMPORARY TABLE tmp (a smallint) ON COMMIT DELETE ROWS;")


def test_sequence():
    out = sql("CREATE SEQUENCE s MINVALUE 1 MAXVALUE 9999999999999999999999999999 START WITH 1 NOCACHE NOORDER NOCYCLE;")
    assert out == "CREATE SEQUENCE s MINVALUE 1 NO MAXVALUE START WITH 1 NO CYCLE;"


def test_index():
    out = sql('CREATE BITMAP INDEX "HR"."IX" ON hr.t (a) TABLESPACE users COMPUTE STATISTICS NOLOGGING;')
    assert out == "CREATE INDEX ix ON hr.t (a);"


def test_alter_add_and_modify():
    assert (
        sql("ALTER TABLE t ADD (a NUMBER(2), CONSTRAINT c CHECK (a > 0));")
        == "ALTER TABLE t ADD COLUMN a smallint, ADD CONSTRAINT c CHECK (a > 0);"
    )
    assert (
        sql("ALTER TABLE t MODIFY (a VARCHAR2(9) DEFAULT 'x' NOT NULL);")
        == "ALTER TABLE t ALTER COLUMN a TYPE varchar(9), ALTER COLUMN a SET DEFAULT 'x', ALTER COLUMN a SET NOT NULL;"
    )
    assert sql("ALTER TABLE t MODIFY a NULL;") == "ALTER TABLE t ALTER COLUMN a DROP NOT NULL;"
    assert sql("ALTER TABLE t DROP (a, b);") == "ALTER TABLE t DROP COLUMN a, DROP COLUMN b;"


def test_alter_add_constraint_cleanup():
    out = sql("ALTER TABLE t ADD CONSTRAINT pk PRIMARY KEY (id) USING INDEX TABLESPACE x ENABLE;")
    assert out == "ALTER TABLE t ADD CONSTRAINT pk PRIMARY KEY (id);"


def test_alter_enable_constraint_is_manual():
    r = convert("ALTER TABLE t ENABLE CONSTRAINT c;")
    assert "alter-enable-disable" in {i.rule for i in r.issues}
    assert "ENABLE CONSTRAINT c" in r.sql


def test_view_options():
    out = sql("CREATE OR REPLACE FORCE EDITIONABLE VIEW v AS SELECT 1 x FROM t WITH READ ONLY;")
    assert out == "CREATE OR REPLACE VIEW v AS SELECT 1 x FROM t;"


def test_materialized_view():
    out = sql("CREATE MATERIALIZED VIEW mv BUILD IMMEDIATE REFRESH FAST ON COMMIT AS SELECT * FROM t;")
    assert out == "CREATE MATERIALIZED VIEW mv AS SELECT * FROM t;"


def test_drop_table():
    assert sql("DROP TABLE t CASCADE CONSTRAINTS PURGE;") == "DROP TABLE t CASCADE;"


# --- ROWNUM ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "oracle,postgres",
    [
        ("SELECT * FROM t WHERE ROWNUM <= 10;", "SELECT * FROM t LIMIT 10;"),
        ("SELECT * FROM t WHERE ROWNUM < 10;", "SELECT * FROM t LIMIT 9;"),
        ("SELECT * FROM t WHERE ROWNUM = 1;", "SELECT * FROM t LIMIT 1;"),
        ("SELECT * FROM t WHERE a = 1 AND ROWNUM <= 5;", "SELECT * FROM t WHERE a = 1 LIMIT 5;"),
        ("SELECT * FROM t WHERE ROWNUM <= 5 AND a = 1;", "SELECT * FROM t WHERE a = 1 LIMIT 5;"),
        ("SELECT * FROM t WHERE a = 1 AND ROWNUM <= 5 AND b = 2;", "SELECT * FROM t WHERE a = 1 AND b = 2 LIMIT 5;"),
    ],
)
def test_rownum_to_limit(oracle, postgres):
    assert sql(oracle) == postgres


def test_rownum_with_order_by_is_manual():
    r = convert("SELECT * FROM t WHERE ROWNUM <= 5 ORDER BY a;")
    assert "rownum-order-by" in {i.rule for i in r.issues}


# --- things that need a human ---------------------------------------------------------


@pytest.mark.parametrize(
    "text,rule",
    [
        ("SELECT * FROM a, b WHERE a.id = b.id(+);", "outer-join"),
        ("SELECT level FROM t CONNECT BY PRIOR id = parent_id;", "connect-by"),
        ("SELECT DBMS_RANDOM.VALUE FROM dual;", "oracle-package"),
        ("SELECT * FROM t WHERE a = '';", "empty-string"),
        ("SELECT * FROM t@remote;", "database-link"),
        ("CREATE SYNONYM s FOR t;", "create-synonym"),
        ("BEGIN NULL; END;\n/", "plsql"),
        ("SELECT ROWID FROM t;", "rowid"),
        ("INSERT ALL INTO a VALUES (1) INTO b VALUES (2) SELECT * FROM dual;", "insert-all"),
        ("CREATE TABLE t (a NUMBER) PARTITION BY RANGE (a) (PARTITION p1 VALUES LESS THAN (10));", "partitioning"),
    ],
)
def test_manual_findings(text, rule):
    assert rule in rules(text)


def test_unsupported_statements_are_commented_out():
    out = sql("CREATE PUBLIC SYNONYM s FOR t;")
    assert "-- CREATE PUBLIC SYNONYM s FOR t;" in out


def test_alter_session_current_schema():
    assert sql("ALTER SESSION SET CURRENT_SCHEMA = HR;") == "SET search_path TO hr;"


def test_annotations_can_be_disabled():
    out = convert("SELECT * FROM a, b WHERE a.id = b.id(+);", Options(annotate=False, header=False)).sql
    assert "oramigrate:" not in out
