"""Open DB-API connections from URLs.

* ``oracle://user:password@host:1521/service_name`` (needs ``pip install oramigrate[oracle]``)
* ``postgresql://user:password@host:5432/dbname`` (needs ``pip install oramigrate[postgres]``)
* ``sqlite:///path/to/file.db`` (built in; handy for trying things out)

Passwords can be left out of the URL and supplied through ``ORAMIGRATE_SOURCE_PASSWORD``
/ ``ORAMIGRATE_TARGET_PASSWORD`` so they do not end up in shell history.
"""

from __future__ import annotations

import os
from urllib.parse import unquote, urlparse

__all__ = ["connect", "MissingDriver"]


class MissingDriver(RuntimeError):
    pass


def connect(url: str, password_env: str | None = None):
    parsed = urlparse(url)
    scheme = parsed.scheme.lower().split("+")[0]
    password = unquote(parsed.password) if parsed.password else (os.environ.get(password_env) if password_env else None)

    if scheme == "sqlite":
        import sqlite3

        # SQLAlchemy style: sqlite:///relative.db and sqlite:////absolute/path.db
        path = url.split("://", 1)[1]
        path = path[1:] if path.startswith("/") else path
        return sqlite3.connect(path or ":memory:")

    if scheme == "oracle":
        try:
            import oracledb
        except ImportError as exc:
            raise MissingDriver("Oracle support needs the driver: pip install 'oramigrate[oracle]'") from exc
        oracledb.defaults.fetch_lobs = False
        oracledb.defaults.fetch_decimals = True
        host = parsed.hostname or ""
        dsn = host
        if parsed.port:
            dsn += f":{parsed.port}"
        if parsed.path and parsed.path != "/":
            dsn += parsed.path
        return oracledb.connect(user=unquote(parsed.username or ""), password=password, dsn=dsn)

    if scheme in ("postgres", "postgresql"):
        try:
            import psycopg
        except ImportError:
            psycopg = None
        if psycopg is not None:
            kwargs = {"password": password} if password and not parsed.password else {}
            return psycopg.connect(url.replace("postgresql+psycopg://", "postgresql://"), **kwargs)
        try:
            import psycopg2
        except ImportError as exc:
            raise MissingDriver("PostgreSQL support needs a driver: pip install 'oramigrate[postgres]'") from exc
        kwargs = {"password": password} if password and not parsed.password else {}
        return psycopg2.connect(url, **kwargs)

    raise ValueError(f"unsupported database URL scheme: {parsed.scheme!r} (use oracle://, postgresql:// or sqlite:///)")
