"""Create the account and character tables and upgrade the legacy schema."""

from __future__ import annotations

import json
import sqlite3

try:
    from ..db_compat import normalize_character_columns
except ImportError:
    from db_compat import normalize_character_columns


def apply(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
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
        )
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_characters_owner "
        "ON characters(owner_id, created_at)"
    )
    normalize_character_columns(connection)
