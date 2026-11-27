"""Database helpers."""

from __future__ import annotations

import os
from pathlib import Path

import psycopg

SCHEMA = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


def connect(url: str | None = None) -> psycopg.Connection:
    return psycopg.connect(url or os.environ["DATABASE_URL"])


def apply_schema(conn: psycopg.Connection) -> None:
    """Create any missing tables. Safe to run repeatedly."""
    conn.execute(SCHEMA.read_text())
    conn.commit()


if __name__ == "__main__":
    with connect() as c:
        apply_schema(c)
    print("Schema applied.")
