"""Postgres connection helpers (psycopg 3).

Settings come from the environment / .env (see .env.example). The fallbacks below match the
local docker-compose database, so a fresh clone works without a .env file.
"""

from __future__ import annotations

import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
INIT_SQL = ROOT / "db" / "init.sql"


def conninfo() -> str:
    load_dotenv(ROOT / ".env")
    env = os.environ.get
    return (
        f"host={env('POSTGRES_HOST', 'localhost')} port={env('POSTGRES_PORT', '5433')} "
        f"dbname={env('POSTGRES_DB', 'cct')} user={env('POSTGRES_USER', 'cct')} "
        f"password={env('POSTGRES_PASSWORD', 'cct_password')}"
    )


def connect(schema: str | None = None) -> psycopg.Connection:
    """Autocommit connection. `schema` points the connection at another schema (used by tests)."""
    options = f"-c search_path={schema}" if schema else None
    return psycopg.connect(conninfo(), autocommit=True, options=options, connect_timeout=5)


def init_schema(conn: psycopg.Connection) -> None:
    """Run db/init.sql on this connection (it is safe to run twice)."""
    conn.execute(INIT_SQL.read_text(encoding="utf-8"))
