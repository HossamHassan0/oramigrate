# oramigrate

**Convert Oracle SQL to PostgreSQL, see exactly what needs a human, and prove the data arrived intact.**

[![CI](https://github.com/HossamHassan0/oramigrate/actions/workflows/ci.yml/badge.svg)](https://github.com/HossamHassan0/oramigrate/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.9%2B-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

`oramigrate` is a small, dependency-free Python tool for teams moving from Oracle to PostgreSQL. It does three things:

| Command | What it does |
|---|---|
| `oramigrate convert` | Rewrites Oracle DDL and SQL (schema exports, views, queries) as PostgreSQL. It keeps your formatting and comments. |
| `oramigrate analyze` | Produces an assessment: how much converts automatically, what needs manual work, and a rough effort estimate. |
| `oramigrate validate` | Compares row counts and order-independent checksums between the Oracle source and the PostgreSQL target, table by table. |

It works on plain `.sql` files, offline, so it fits in CI pipelines and code review. You don't need an Oracle client to convert or analyze.

## Install

```bash
pip install oramigrate                 # convert + analyze (no dependencies)
pip install "oramigrate[all]"          # + validate against Oracle and PostgreSQL
```

## Quick start

```bash
# Convert a schema export
oramigrate convert hr_schema.sql -o hr_schema.pg.sql

# Convert a whole folder, one output file per input
oramigrate convert ./oracle_ddl/ -d ./postgres_ddl/

# How big is this migration?
oramigrate analyze ./oracle_ddl/ --format markdown -o assessment.md

# After loading the data: does it match?
export ORAMIGRATE_SOURCE_PASSWORD=...  ORAMIGRATE_TARGET_PASSWORD=...
oramigrate validate \
  --source oracle://hr@db-host:1521/ORCLPDB1 \
  --target postgresql://hr@pg-host:5432/hr \
  --tables HR.EMPLOYEES,HR.DEPARTMENTS
```

## Before and after

```sql
-- Oracle (DBMS_METADATA export)
CREATE TABLE "HR"."EMPLOYEES"
   ( "EMPLOYEE_ID" NUMBER(6,0),
     "EMAIL" VARCHAR2(25 BYTE) CONSTRAINT "EMP_EMAIL_NN" NOT NULL ENABLE,
     "HIRE_DATE" DATE DEFAULT SYSDATE,
     "EXTERNAL_REF" RAW(16) DEFAULT SYS_GUID(),
     "ANNUAL_SALARY" NUMBER GENERATED ALWAYS AS ("SALARY"*12) VIRTUAL,
     CONSTRAINT "EMP_EMP_ID_PK" PRIMARY KEY ("EMPLOYEE_ID")
       USING INDEX TABLESPACE "USERS" ENABLE
   ) SEGMENT CREATION IMMEDIATE PCTFREE 10 NOCOMPRESS LOGGING TABLESPACE "USERS";
```

```sql
-- PostgreSQL (oramigrate)
CREATE TABLE hr.employees
   ( employee_id integer,
     email varchar(25) CONSTRAINT emp_email_nn NOT NULL,
     hire_date timestamp(0) DEFAULT LOCALTIMESTAMP(0),
     external_ref uuid DEFAULT gen_random_uuid(),
     annual_salary numeric GENERATED ALWAYS AS (salary*12) STORED,
     CONSTRAINT emp_emp_id_pk PRIMARY KEY (employee_id)
   );
```

Anything that can't be converted safely stays in the output with a comment above it, so a reviewer can't miss it:

```sql
-- oramigrate: [MANUAL] outer-join: Oracle (+) outer join syntax: rewrite as ANSI LEFT/RIGHT JOIN.
SELECT e.name, d.name FROM emp e, dept d WHERE e.dept_id = d.id(+);
```

See [`examples/hr_schema.sql`](examples/hr_schema.sql) and its converted output [`examples/hr_schema.pg.sql`](examples/hr_schema.pg.sql).

## What gets converted

**Data types:** `NUMBER(p,s)` becomes `smallint`/`integer`/`bigint`/`numeric` based on precision and scale. `VARCHAR2`/`NVARCHAR2` become `varchar`, `CLOB` becomes `text`, `BLOB`/`RAW` become `bytea`, `DATE` becomes `timestamp(0)`, `TIMESTAMP WITH [LOCAL] TIME ZONE` becomes `timestamptz`, and `INTERVAL`, `XMLTYPE`, `BINARY_FLOAT`/`DOUBLE` are mapped too. A `RAW(16) DEFAULT SYS_GUID()` column becomes `uuid`. Run `oramigrate types` for the full table.

**DDL:**
- Storage clauses are removed: `TABLESPACE`, `PCTFREE`, `STORAGE(...)`, `LOGGING`, `COMPRESS`, `SEGMENT CREATION`, `LOB ... STORE AS`, `USING INDEX ...`, and `ENABLE`/`VALIDATE`.
- Identity columns: `ON NULL` is removed and the options are wrapped in parentheses.
- Virtual columns become `GENERATED ALWAYS AS (...) STORED`.
- Sequences: `NOCACHE`, `NOORDER` and similar are removed, `NOCYCLE` becomes `NO CYCLE`, and a `MAXVALUE` too large for `bigint` becomes `NO MAXVALUE`.
- `GLOBAL TEMPORARY` tables, `BITMAP` indexes and schema-qualified index names are handled.
- `FORCE`/`EDITIONABLE` views and `WITH READ ONLY` are handled.
- Materialized view refresh options are removed.
- `ALTER TABLE ... ADD (...)` / `MODIFY (...)` / `DROP (...)` are rewritten.
- `DROP ... CASCADE CONSTRAINTS PURGE` becomes `DROP ... CASCADE`.

**SQL:**
- `NVL` → `COALESCE`.
- `NVL2` and `DECODE` become `CASE`. `DECODE` keeps Oracle's NULL-matching behaviour.
- `SYSDATE`/`SYSTIMESTAMP` are mapped, and `FROM DUAL` is removed.
- `seq.NEXTVAL` → `nextval('seq')`.
- `MINUS` → `EXCEPT`.
- `LISTAGG ... WITHIN GROUP` → `string_agg`.
- `TRUNC(date, 'MM')` → `date_trunc`.
- `ADD_MONTHS`, `INSTR`, `TO_NUMBER`, `TO_DATE` with a time format, `REGEXP_LIKE`, `REGEXP_REPLACE` (which replaces every match, as in Oracle), `BITAND`, `LAST_DAY`.
- `q'[...]'` strings.
- `WHERE ROWNUM <= n` → `LIMIT n`, but only when that's safe.

**Identifiers:** Oracle-style `"UPPER_CASE"` quoted names become normal lower-case PostgreSQL names. Column names that are reserved words in PostgreSQL get quoted.

**Scripts:** SQL*Plus commands (`SET`, `PROMPT`, `SPOOL`, `WHENEVER`, ...) are commented out. Statements ending with `/` and PL/SQL blocks are detected.

## What gets flagged for a human

`analyze` (and comments in `convert` output) point out what still needs a person:

- `(+)` outer joins
- `CONNECT BY` hierarchical queries
- PL/SQL (procedures, packages, triggers)
- `DBMS_*`/`UTL_*` calls
- Database links and synonyms
- `ROWNUM` inside `ORDER BY` queries
- `''` being NULL in Oracle
- `ROWID`
- `PIVOT`
- `INSERT ALL`
- Partitioning syntax
- `MONTHS_BETWEEN`
- `SYS_CONTEXT`
- Global temporary table semantics
- and more

See [docs/rules.md](docs/rules.md).

## How `validate` works

Each row is normalized to a canonical byte string. This makes Oracle and PostgreSQL driver values agree: `NUMBER` vs `Decimal`, `DATE` vs `datetime`, `RAW(16)` vs `uuid`. Each normalized row is hashed, and the hashes are summed. The result doesn't depend on row order, so there's no `ORDER BY` and no collation mismatch between the two databases. It streams the rows, so memory use stays flat. Use `--count-only` for a fast first pass.

The exit code is `0` when every table matches and `3` otherwise, so you can add it to a cut-over pipeline.

## Use it from Python

```python
from oramigrate import convert

result = convert(open("schema.sql").read())
print(result.sql)
for issue in result.issues:
    print(issue.line, issue.severity, issue.rule, issue.message)
```

## How it compares

[ora2pg](https://github.com/darold/ora2pg) is the established, full-featured migration tool. It connects to a live Oracle database and exports everything, including data and PL/SQL. **oramigrate is complementary.** It's a lightweight Python library and CLI that works on SQL files you already have, gives reviewable output with inline notes, and verifies data after any migration method (ora2pg, AWS DMS, custom ETL...).

## Limitations

oramigrate is a token-based converter, not a full Oracle parser. It handles the code that Oracle tools generate (exports, DDL dumps) and typical hand-written SQL well. Always review the output and run it against a test database before production. PL/SQL is detected and flagged but not translated (yet).

## Roadmap

- [ ] Convert simple `(+)` outer joins to ANSI joins
- [ ] Convert simple `CONNECT BY` queries to `WITH RECURSIVE`
- [ ] Partitioned tables → `PARTITION BY` / `PARTITION OF`
- [ ] Basic PL/SQL → PL/pgSQL for functions and triggers
- [ ] `validate`: per-column diff to locate mismatching rows
- [ ] `--target-version` to emit SQL for older PostgreSQL releases

## Contributing

Contributions are very welcome, especially **Oracle constructs that oramigrate doesn't handle yet**. Open an issue with the Oracle SQL and the PostgreSQL you expected, and we'll turn it into a test case. See [CONTRIBUTING.md](CONTRIBUTING.md). Issues labelled [`good first issue`](https://github.com/HossamHassan0/oramigrate/labels/good%20first%20issue) are a good place to start.

## License

MIT © Hossam Hassan
