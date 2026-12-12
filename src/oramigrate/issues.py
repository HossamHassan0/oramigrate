"""Findings reported while converting or analyzing a script."""

from __future__ import annotations

from dataclasses import asdict, dataclass

__all__ = ["Issue", "SEVERITIES", "IssueCollector"]

# info    - converted automatically, worth knowing about
# warning - converted, but behaviour may differ; review it
# manual  - not converted; a person has to rewrite it
SEVERITIES = ("info", "warning", "manual")


@dataclass(frozen=True)
class Issue:
    rule: str
    severity: str
    message: str
    line: int = 0
    statement: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


class IssueCollector:
    """Collects issues for one statement, ignoring duplicates."""

    def __init__(self, line: int = 0, statement: str = "") -> None:
        self.line = line
        self.statement = statement
        self.items: list[Issue] = []
        self._seen: set[tuple[str, str]] = set()

    def add(self, rule: str, severity: str, message: str) -> None:
        if severity not in SEVERITIES:
            raise ValueError(f"unknown severity {severity!r}")
        key = (rule, message)
        if key in self._seen:
            return
        self._seen.add(key)
        self.items.append(Issue(rule, severity, message, self.line, self.statement))

    def info(self, rule: str, message: str) -> None:
        self.add(rule, "info", message)

    def warning(self, rule: str, message: str) -> None:
        self.add(rule, "warning", message)

    def manual(self, rule: str, message: str) -> None:
        self.add(rule, "manual", message)
