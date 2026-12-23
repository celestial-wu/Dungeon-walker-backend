"""SQLite connection and schema initialization helpers."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

try:
    from .config import DEFAULT_DB_PATH
    from .progression import EXPERIENCE_THRESHOLDS, experience_cap_for_level
except ImportError:
    from config import DEFAULT_DB_PATH
    from progression import EXPERIENCE_THRESHOLDS, experience_cap_for_level


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_db_path() -> Path:
    path = Path(os.getenv("DUNGEON_DB_PATH", str(DEFAULT_DB_PATH)))
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def connect_db(app) -> sqlite3.Connection:
    connection = sqlite3.connect(app.config.get("DATABASE", str(get_db_path())))
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def serialize_request(payload: dict) -> str:
    """Normalize old and current creation requests for idempotent retries."""
    fields = {key: value for key, value in payload.items() if key != "alignment"}
    return json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def init_db(app) -> None:
    with closing(connect_db(app)) as connection:
        connection.executescript(
            """
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS characters (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                name TEXT NOT NULL,
                rule_set TEXT NOT NULL,
                level INTEGER NOT NULL,
                experience_points INTEGER NOT NULL DEFAULT 0,
                species_id TEXT NOT NULL,
                lineage_id TEXT,
                class_id TEXT NOT NULL,
                subclass_id TEXT,
                background_id TEXT NOT NULL,
                base_ability_scores_json TEXT NOT NULL,
                final_ability_scores_json TEXT NOT NULL,
                choices_json TEXT NOT NULL,
                derived_stats_json TEXT NOT NULL,
                rules_snapshot_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                idempotency_key TEXT,
                request_payload_json TEXT,
                UNIQUE(owner_id, idempotency_key)
            );
            CREATE INDEX IF NOT EXISTS idx_characters_owner ON characters(owner_id, created_at);
            CREATE TABLE IF NOT EXISTS game_states (
                character_id TEXT PRIMARY KEY REFERENCES characters(id) ON DELETE CASCADE,
                state_version INTEGER NOT NULL DEFAULT 1,
                current_location_id TEXT NOT NULL DEFAULT 'camp',
                time_of_day TEXT NOT NULL DEFAULT 'day',
                hp_current INTEGER NOT NULL,
                hp_temporary INTEGER NOT NULL DEFAULT 0,
                injuries INTEGER NOT NULL DEFAULT 0,
                tactic_id TEXT NOT NULL DEFAULT 'balanced',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                content_version TEXT NOT NULL DEFAULT '1'
            );
            """
        )
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(characters)")}
        if "experience_points" not in columns:
            connection.execute("ALTER TABLE characters ADD COLUMN experience_points INTEGER NOT NULL DEFAULT 0")
            for level, total in EXPERIENCE_THRESHOLDS.items():
                connection.execute(
                    "UPDATE characters SET experience_points = ? WHERE level = ?",
                    (total, level),
                )
            connection.execute(
                "UPDATE characters SET experience_points = ? WHERE level > ?",
                (EXPERIENCE_THRESHOLDS[max(EXPERIENCE_THRESHOLDS)], max(EXPERIENCE_THRESHOLDS)),
            )
        maximum_experience = experience_cap_for_level()
        if maximum_experience is not None:
            connection.execute(
                "UPDATE characters SET experience_points = ? WHERE experience_points > ?",
                (maximum_experience, maximum_experience),
            )
        if "request_payload_json" not in columns:
            connection.execute("ALTER TABLE characters ADD COLUMN request_payload_json TEXT")
        if "alignment" in columns:
            # The original request is also stored for idempotency comparisons.
            rows = connection.execute(
                """SELECT id, request_payload_json FROM characters
                   WHERE request_payload_json LIKE '%"alignment"%'"""
            ).fetchall()
            for row in rows:
                payload = json.loads(row["request_payload_json"])
                if "alignment" in payload:
                    connection.execute(
                        "UPDATE characters SET request_payload_json = ? WHERE id = ?",
                        (serialize_request(payload), row["id"]),
                    )
            connection.execute("ALTER TABLE characters DROP COLUMN alignment")
        connection.commit()
