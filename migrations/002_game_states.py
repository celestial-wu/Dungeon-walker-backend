"""Create the authoritative single-character adventure state table."""

from __future__ import annotations

import sqlite3


def apply(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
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
        )
        """
    )
