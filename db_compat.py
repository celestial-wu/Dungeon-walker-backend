"""Compatibility upgrades shared by the initial schema migration."""

from __future__ import annotations

import json
import sqlite3

try:
    from .progression import EXPERIENCE_THRESHOLDS, experience_cap_for_level
except ImportError:
    from progression import EXPERIENCE_THRESHOLDS, experience_cap_for_level


def serialize_request(payload: dict) -> str:
    """Normalize old and current creation requests for idempotent retries."""
    fields = {key: value for key, value in payload.items() if key != "alignment"}
    return json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def normalize_character_columns(connection: sqlite3.Connection) -> None:
    """Bring databases created before numbered migrations to the current columns."""
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(characters)")}
    if "experience_points" not in columns:
        connection.execute(
            "ALTER TABLE characters ADD COLUMN experience_points INTEGER NOT NULL DEFAULT 0"
        )
        for level, total in EXPERIENCE_THRESHOLDS.items():
            connection.execute(
                "UPDATE characters SET experience_points = ? WHERE level = ?",
                (total, level),
            )
        connection.execute(
            "UPDATE characters SET experience_points = ? WHERE level > ?",
            (EXPERIENCE_THRESHOLDS[max(EXPERIENCE_THRESHOLDS)], max(EXPERIENCE_THRESHOLDS)),
        )
    if "request_payload_json" not in columns:
        connection.execute("ALTER TABLE characters ADD COLUMN request_payload_json TEXT")
    if "alignment" in columns:
        rows = connection.execute(
            """
            SELECT id, request_payload_json FROM characters
            WHERE request_payload_json LIKE '%"alignment"%'
            """
        ).fetchall()
        for row in rows:
            if not row["request_payload_json"]:
                continue
            payload = json.loads(row["request_payload_json"])
            if "alignment" in payload:
                connection.execute(
                    "UPDATE characters SET request_payload_json = ? WHERE id = ?",
                    (serialize_request(payload), row["id"]),
                )
        connection.execute("ALTER TABLE characters DROP COLUMN alignment")
    maximum_experience = experience_cap_for_level()
    if maximum_experience is not None:
        connection.execute(
            "UPDATE characters SET experience_points = ? WHERE experience_points > ?",
            (maximum_experience, maximum_experience),
        )
