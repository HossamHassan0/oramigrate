# Contributing to oramigrate

Thanks for helping! The most valuable contribution is a real Oracle construct that
oramigrate gets wrong or doesn't handle. Every one of those becomes a test case.

## Reporting a conversion gap

Open a **Conversion gap** issue with:

1. The Oracle SQL (shortened as much as possible, with anything confidential removed)
2. What oramigrate produced (`oramigrate convert file.sql`)
3. The PostgreSQL you expected, and your PostgreSQL version

## Development setup

```bash
git clone https://github.com/HossamHassan0/oramigrate.git
cd oramigrate
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,postgres]"
pytest
ruff check . && ruff format --check .
```

To also run the converted example schema against a real PostgreSQL:

```bash
export ORAMIGRATE_TEST_PG_URL=postgresql://postgres:postgres@localhost:5432/postgres
pytest tests/test_postgres_syntax.py
```

## How the code is organised

| Module | Responsibility |
|---|---|
| `tokenizer.py` | Lossless tokenizer (`render(tokenize(s)) == s`) and token helpers |
| `splitter.py` | Splits scripts into SQL / PL/SQL / SQL*Plus statements |
| `expressions.py` | Function and keyword rewrites (`NVL`, `DECODE`, `SYSDATE`, ...) |
| `datatypes.py` | Oracle → PostgreSQL type mapping |
| `ddl.py` | Storage clauses, sequences, views, `ALTER TABLE`, ... |
| `queries.py` | `ROWNUM` → `LIMIT`, identifiers, `q'[...]'` strings |
| `converter.py` | Runs the passes per statement and adds residual checks |
| `report.py` | `analyze` output |
| `validate.py` / `connections.py` | Data validation |

### Adding a function rewrite

1. Write a function in `expressions.py` that takes the (already converted) argument
   strings and returns the PostgreSQL text, or `None` to leave the call alone.
2. Register it in `CALLS`.
3. Add a case to `test_expressions` in `tests/test_convert.py`.

### Adding a finding

Call `issues.info(...)`, `issues.warning(...)` or `issues.manual(...)` with a short
kebab-case rule id and a message that tells the reader **what to do**. Then run
`python scripts/gen_rules_doc.py` to update `docs/rules.md`.

## Ground rules

- Every behaviour change comes with a test.
- Converted output that has no `manual` finding must be valid PostgreSQL. The
  `test_postgres_syntax.py` tests check this with the real PostgreSQL parser.
- When a conversion might change behaviour, add a `warning`. Don't be silently clever.
- Be kind in reviews and issues. See [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
