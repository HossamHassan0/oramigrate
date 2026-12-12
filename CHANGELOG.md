# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-12-12

### Added
- `oramigrate convert`: Oracle DDL/SQL → PostgreSQL (data types, storage clauses,
  identity and virtual columns, sequences, views, materialized views, ALTER TABLE,
  common functions, ROWNUM → LIMIT, quoted identifiers, SQL*Plus commands).
- `oramigrate analyze`: assessment report in text, Markdown or JSON.
- `oramigrate validate`: row count and order-independent checksum comparison
  between Oracle and PostgreSQL (or SQLite) tables.
- `oramigrate types`: prints the data type mapping.
