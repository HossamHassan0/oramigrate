"""Migration assessment reports built from conversion results."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from typing import Dict, List, Sequence, Tuple

from .converter import ConversionResult

__all__ = ["Assessment", "assess", "format_text", "format_markdown", "format_json"]

# Rough effort per finding, in minutes, used only for a ballpark estimate.
_EFFORT = {"info": 0, "warning": 5, "manual": 30}
_PLSQL_EFFORT = 120


@dataclass
class Assessment:
    files: List[Tuple[str, ConversionResult]]

    @property
    def statements(self):
        return [s for _, r in self.files for s in r.statements if s.source.kind != "empty"]

    @property
    def issues(self):
        return [i for _, r in self.files for i in r.issues]

    def severity_counts(self) -> Dict[str, int]:
        c = Counter(i.severity for i in self.issues)
        return {k: c.get(k, 0) for k in ("info", "warning", "manual")}

    def type_counts(self) -> Dict[str, int]:
        return dict(Counter(s.type for s in self.statements).most_common())

    def rule_counts(self) -> List[Tuple[str, str, int, str]]:
        c: Counter = Counter()
        sev: Dict[str, str] = {}
        msg: Dict[str, str] = {}
        for i in self.issues:
            c[i.rule] += 1
            sev[i.rule] = i.severity
            msg.setdefault(i.rule, i.message)
        order = {"manual": 0, "warning": 1, "info": 2}
        rows = [(r, sev[r], n, msg[r]) for r, n in c.items()]
        return sorted(rows, key=lambda x: (order[x[1]], -x[2], x[0]))

    def automatic_ratio(self) -> float:
        stmts = [s for s in self.statements if s.source.kind != "sqlplus"]
        if not stmts:
            return 1.0
        auto = sum(1 for s in stmts if not any(i.severity == "manual" for i in s.issues))
        return auto / len(stmts)

    def effort_hours(self) -> float:
        minutes = 0
        for s in self.statements:
            for i in s.issues:
                minutes += _PLSQL_EFFORT if i.rule == "plsql" else _EFFORT[i.severity]
        return round(minutes / 60, 1)

    def to_dict(self) -> dict:
        return {
            "files": [name for name, _ in self.files],
            "statements": len(self.statements),
            "statement_types": self.type_counts(),
            "converted_automatically": round(self.automatic_ratio(), 3),
            "severity": self.severity_counts(),
            "estimated_manual_hours": self.effort_hours(),
            "rules": [{"rule": r, "severity": s, "count": n, "message": m} for r, s, n, m in self.rule_counts()],
            "issues": [dict(i.to_dict(), file=name) for name, r in self.files for i in r.issues],
        }


def assess(files: Sequence[Tuple[str, ConversionResult]]) -> Assessment:
    return Assessment(list(files))


def format_json(a: Assessment) -> str:
    return json.dumps(a.to_dict(), indent=2)


def format_text(a: Assessment, details: bool = True) -> str:
    sev = a.severity_counts()
    lines = [
        "oramigrate assessment",
        "=====================",
        f"Files:                    {len(a.files)}",
        f"Statements:               {len(a.statements)}",
        f"Converted automatically:  {a.automatic_ratio():.0%}",
        f"Findings:                 {sev['manual']} manual, {sev['warning']} warnings, {sev['info']} info",
        f"Rough manual effort:      {a.effort_hours()} hours",
        "",
        "Statements by type:",
    ]
    for t, n in a.type_counts().items():
        lines.append(f"  {t:<28} {n}")
    rules = a.rule_counts()
    if rules:
        lines += ["", "Findings by rule:"]
        for r, s, n, m in rules:
            lines.append(f"  [{s.upper():<7}] {r:<26} x{n:<4} {m}")
    if details:
        detail = [(name, i) for name, r in a.files for i in r.issues if i.severity != "info"]
        if detail:
            lines += ["", "Where to look:"]
            for name, i in detail:
                lines.append(f"  {name}:{i.line}  [{i.severity}] {i.rule} ({i.statement})")
    return "\n".join(lines) + "\n"


def format_markdown(a: Assessment) -> str:
    sev = a.severity_counts()
    out = [
        "# Oracle → PostgreSQL migration assessment",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Files | {len(a.files)} |",
        f"| Statements | {len(a.statements)} |",
        f"| Converted automatically | {a.automatic_ratio():.0%} |",
        f"| Manual findings | {sev['manual']} |",
        f"| Warnings | {sev['warning']} |",
        f"| Rough manual effort | {a.effort_hours()} h |",
        "",
        "## Statements by type",
        "",
        "| Type | Count |",
        "|---|---|",
    ]
    out += [f"| {t} | {n} |" for t, n in a.type_counts().items()]
    rules = a.rule_counts()
    if rules:
        out += ["", "## Findings", "", "| Severity | Rule | Count | What to do |", "|---|---|---|---|"]
        out += [f"| {s} | `{r}` | {n} | {m} |" for r, s, n, m in rules]
    return "\n".join(out) + "\n"
