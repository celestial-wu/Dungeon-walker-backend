"""Create logs and idempotency storage for state-changing game actions."""

from __future__ import annotations

import sqlite3


def apply(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS game_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            event_id TEXT NOT NULL UNIQUE,
            event_type TEXT NOT NULL,
            message TEXT NOT NULL,
            detail_json TEXT NOT NULL DEFAULT '{}',
            location_id TEXT,
            created_at TEXT NOT NULL,
            visibility TEXT NOT NULL DEFAULT 'character'
        )
        """
    )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_game_logs_character_id
        ON game_logs(character_id, id)
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS game_action_requests (
            character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            idempotency_key TEXT NOT NULL,
            request_hash TEXT NOT NULL,
            response_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (character_id, idempotency_key)
        )
        """
    )
