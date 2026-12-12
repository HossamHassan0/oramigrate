#!/usr/bin/env bash
# Creates labels and a first set of well-scoped issues so new contributors have
# somewhere to start. Run once after pushing the repository:
#   gh auth login && bash scripts/create_starter_issues.sh
set -euo pipefail

gh label create "good first issue" --color 7057ff --description "Small, well-scoped, good for newcomers" --force
gh label create "help wanted" --color 008672 --description "Bigger task, help appreciated" --force
gh label create "conversion-gap" --color d93f0b --description "Oracle construct not converted (correctly)" --force
gh label create "validate" --color 0e8a16 --description "The validate command" --force

issue() { gh issue create --title "$1" --label "$2" --body "$3"; }

issue "SUBSTR(s, 0, n) should behave like SUBSTR(s, 1, n)" "good first issue,conversion-gap" \
"Oracle treats a start position of 0 as 1, but PostgreSQL does not:
\`substr('abcdef', 0, 3)\` returns \`'ab'\` in PostgreSQL and \`'abc'\` in Oracle.

When the second argument is the literal \`0\`, rewrite it to \`1\` in \`expressions.py\` (add a \`SUBSTR\` entry to \`CALLS\`).
If the position is not a literal, add an \`info\` finding instead. Add test cases to \`test_expressions\`."

issue "Convert NEXT_DAY(d, 'MONDAY')" "good first issue,conversion-gap" \
"\`NEXT_DAY\` is currently flagged as manual. For a literal English day name it can be written as
\`d + ((7 + <dow> - EXTRACT(dow FROM d)::int - 1) % 7 + 1) * INTERVAL '1 day'\`.
Implement it for literal day names only and keep the manual finding otherwise."

issue "Approximate MONTHS_BETWEEN" "good first issue,conversion-gap" \
"Convert \`MONTHS_BETWEEN(a, b)\` to
\`(EXTRACT(year FROM age(a, b)) * 12 + EXTRACT(month FROM age(a, b)) + EXTRACT(day FROM age(a, b)) / 31.0)\`
and add a \`warning\` that fractional results can differ slightly from Oracle."

issue "Convert NANVL and LNNVL" "good first issue,conversion-gap" \
"- \`NANVL(x, y)\` → \`CASE WHEN x = 'NaN' THEN y ELSE x END\`
- \`LNNVL(cond)\` → \`(cond) IS NOT TRUE\`

Add both to \`CALLS\` in \`expressions.py\` with tests."

issue "validate: --where option to compare a slice of a big table" "good first issue,validate" \
"For very large tables people want to check e.g. the last month only. Add \`--where \"created_at >= DATE '2026-01-01'\"\`
that is appended to both queries. Note the expression must be valid in both databases."

issue "Rewrite simple (+) outer joins as ANSI joins" "help wanted,conversion-gap" \
"Handle the common two-table case: \`FROM a, b WHERE a.id = b.id(+) AND ...\` → \`FROM a LEFT JOIN b ON a.id = b.id WHERE ...\`.
Multi-column joins on the same table pair should become one ON clause. Anything more complex keeps the manual finding."

issue "Convert simple CONNECT BY queries to WITH RECURSIVE" "help wanted,conversion-gap" \
"Start with \`START WITH col IS NULL CONNECT BY PRIOR id = parent_id\` and support \`LEVEL\`."

issue "Partitioned tables: PARTITION BY RANGE/LIST → PostgreSQL declarative partitioning" "help wanted,conversion-gap" \
"Turn \`PARTITION BY RANGE (d) (PARTITION p1 VALUES LESS THAN (...), ...)\` into the parent table plus
\`CREATE TABLE p1 PARTITION OF t FOR VALUES FROM (...) TO (...)\` statements."

issue "Option: map NUMBER(1) flags to boolean" "enhancement" \
"Many Oracle schemas use \`NUMBER(1) CHECK (x IN (0,1))\` as a boolean. Add an opt-in \`--booleans\` flag that converts these to \`boolean\`."
