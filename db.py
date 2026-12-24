"""SQLite connection and schema initialization helpers."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

try:
    from .config import DEFAULT_DB_PATH
    from .db_compat import normalize_character_columns, serialize_request
    from .migrations import run_migrations
except ImportError:
    from config import DEFAULT_DB_PATH
    from db_compat import normalize_character_columns, serialize_request
    from migrations import run_migrations


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_db_path() -> Path:
    path = Path(os.getenv("DUNGEON_DB_PATH", str(DEFAULT_DB_PATH)))
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def connect_db(app) -> sqlite3.Connection:
    connection = sqlite3.connect(app.config.get("DATABASE", str(get_db_path())))
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 5000")
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def init_db(app) -> None:
    with closing(connect_db(app)) as connection:
        run_migrations(connection)
        # Keep the pre-migration character upgrade safe for databases created by older builds.
        normalize_character_columns(connection)
        connection.commit()
