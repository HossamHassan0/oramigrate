"""Command line interface: ``oramigrate convert | analyze | validate | types``."""

from __future__ import annotations

import argparse
import os
import sys
from typing import List, Optional, Sequence, Tuple

from . import __version__
from .converter import ConversionResult, Options, convert
from .datatypes import TYPE_TABLE


def _read_inputs(paths: Sequence[str]) -> List[Tuple[str, str]]:
    files: List[Tuple[str, str]] = []
    for p in paths:
        if p == "-":
            files.append(("<stdin>", sys.stdin.read()))
        elif os.path.isdir(p):
            for root, _, names in os.walk(p):
                for name in sorted(names):
                    if name.lower().endswith((".sql", ".ddl", ".pks", ".pkb", ".prc", ".fnc", ".trg", ".vw")):
                        full = os.path.join(root, name)
                        with open(full, encoding="utf-8", errors="replace") as fh:
                            files.append((full, fh.read()))
        else:
            with open(p, encoding="utf-8", errors="replace") as fh:
                files.append((p, fh.read()))
    return files


def _options(args) -> Options:
    return Options(
        annotate=not args.no_annotate,
        lowercase_identifiers=not args.keep_case,
        header=not args.no_header,
    )


def cmd_convert(args) -> int:
    files = _read_inputs(args.inputs)
    opts = _options(args)
    results: List[Tuple[str, ConversionResult]] = [(name, convert(text, opts)) for name, text in files]

    if args.output_dir:
        os.makedirs(args.output_dir, exist_ok=True)
        for name, res in results:
            base = os.path.splitext(os.path.basename(name if name != "<stdin>" else "stdin.sql"))[0]
            out_path = os.path.join(args.output_dir, base + ".pg.sql")
            with open(out_path, "w", encoding="utf-8") as fh:
                fh.write(res.sql)
            print(f"wrote {out_path}", file=sys.stderr)
    else:
        text = "\n".join(res.sql for _, res in results)
        if args.output and args.output != "-":
            with open(args.output, "w", encoding="utf-8") as fh:
                fh.write(text)
        else:
            sys.stdout.write(text)

    manual = sum(1 for _, r in results for i in r.issues if i.severity == "manual")
    warnings = sum(1 for _, r in results for i in r.issues if i.severity == "warning")
    if not args.quiet:
        print(f"oramigrate: {manual} statement(s) need manual work, {warnings} warning(s).", file=sys.stderr)
    if args.strict and manual:
        return 2
    return 0


def cmd_analyze(args) -> int:
    from .report import assess, format_json, format_markdown, format_text

    files = _read_inputs(args.inputs)
    opts = Options()
    a = assess([(name, convert(text, opts)) for name, text in files])
    if args.format == "json":
        out = format_json(a)
    elif args.format == "markdown":
        out = format_markdown(a)
    else:
        out = format_text(a, details=not args.summary)
    if args.output and args.output != "-":
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(out)
    else:
        sys.stdout.write(out)
    return 2 if args.strict and a.severity_counts()["manual"] else 0


def cmd_validate(args) -> int:
    from .connections import MissingDriver, connect
    from .validate import compare_tables, format_results

    tables: List[str] = []
    if args.tables:
        tables += [t for t in args.tables.split(",") if t.strip()]
    if args.tables_file:
        with open(args.tables_file, encoding="utf-8") as fh:
            tables += [line.strip() for line in fh if line.strip() and not line.startswith("#")]
    if not tables:
        print("oramigrate: give --tables or --tables-file", file=sys.stderr)
        return 1
    try:
        src = connect(args.source, "ORAMIGRATE_SOURCE_PASSWORD")
        dst = connect(args.target, "ORAMIGRATE_TARGET_PASSWORD")
    except (MissingDriver, ValueError) as exc:
        print(f"oramigrate: {exc}", file=sys.stderr)
        return 1

    def progress(r):
        if not args.quiet and args.format == "text":
            print(f"  checked {r.source_table}: {r.status}", file=sys.stderr)

    results = compare_tables(
        src, dst, tables, checksum=not args.count_only, target_schema=args.target_schema, rstrip=args.rstrip, progress=progress
    )
    sys.stdout.write(format_results(results, args.format))
    return 0 if all(r.status == "ok" for r in results) else 3


def cmd_types(args) -> int:
    width = max(len(o) for o, _ in TYPE_TABLE)
    print(f"{'Oracle'.ljust(width)}  PostgreSQL")
    print(f"{'-' * width}  {'-' * 24}")
    for o, p in TYPE_TABLE:
        print(f"{o.ljust(width)}  {p}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="oramigrate",
        description="Convert Oracle SQL to PostgreSQL, assess migration effort, and verify migrated data.",
    )
    p.add_argument("--version", action="version", version=f"oramigrate {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("convert", help="convert Oracle SQL files to PostgreSQL")
    c.add_argument("inputs", nargs="+", help="SQL files or directories ('-' for stdin)")
    c.add_argument("-o", "--output", help="output file (default: stdout)")
    c.add_argument("-d", "--output-dir", help="write one <name>.pg.sql per input file into this directory")
    c.add_argument("--no-annotate", action="store_true", help="do not add 'oramigrate:' review comments")
    c.add_argument("--no-header", action="store_true", help="do not add the header comment")
    c.add_argument("--keep-case", action="store_true", help='keep "QUOTED_UPPERCASE" identifiers as they are')
    c.add_argument("--strict", action="store_true", help="exit with code 2 if anything needs manual work")
    c.add_argument("-q", "--quiet", action="store_true")
    c.set_defaults(func=cmd_convert)

    a = sub.add_parser("analyze", help="report what converts automatically and what needs manual work")
    a.add_argument("inputs", nargs="+", help="SQL files or directories ('-' for stdin)")
    a.add_argument("-f", "--format", choices=("text", "markdown", "json"), default="text")
    a.add_argument("-o", "--output", help="output file (default: stdout)")
    a.add_argument("--summary", action="store_true", help="omit the per-statement list")
    a.add_argument("--strict", action="store_true", help="exit with code 2 if anything needs manual work")
    a.set_defaults(func=cmd_analyze)

    v = sub.add_parser("validate", help="compare row counts and checksums between Oracle and PostgreSQL")
    v.add_argument("--source", required=True, help="source URL, e.g. oracle://user@host:1521/ORCLPDB1")
    v.add_argument("--target", required=True, help="target URL, e.g. postgresql://user@host:5432/db")
    v.add_argument("--tables", help="comma-separated source tables, e.g. HR.EMPLOYEES,HR.DEPARTMENTS")
    v.add_argument("--tables-file", help="file with one source table per line")
    v.add_argument("--target-schema", help="schema of the target tables (default: same as source, lower case)")
    v.add_argument("--count-only", action="store_true", help="compare row counts only (fast)")
    v.add_argument("--rstrip", action="store_true", help="ignore trailing spaces in strings (CHAR columns)")
    v.add_argument("-f", "--format", choices=("text", "json"), default="text")
    v.add_argument("-q", "--quiet", action="store_true")
    v.set_defaults(func=cmd_validate)

    t = sub.add_parser("types", help="print the Oracle -> PostgreSQL type mapping")
    t.set_defaults(func=cmd_types)
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except FileNotFoundError as exc:
        print(f"oramigrate: {exc}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
