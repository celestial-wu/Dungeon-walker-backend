"""Create character wallets and an auditable currency ledger."""

from __future__ import annotations

import sqlite3


def apply(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS character_wallets (
            character_id TEXT PRIMARY KEY REFERENCES characters(id) ON DELETE CASCADE,
            copper_total INTEGER NOT NULL DEFAULT 0 CHECK (copper_total >= 0),
            updated_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS currency_ledger (
            id TEXT PRIMARY KEY,
            character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            action_event_id TEXT NOT NULL UNIQUE,
            delta_copper INTEGER NOT NULL CHECK (delta_copper <> 0),
            balance_after INTEGER NOT NULL CHECK (balance_after >= 0),
            reason_code TEXT NOT NULL CHECK (length(reason_code) BETWEEN 1 AND 64),
            created_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_currency_ledger_character_time
        ON currency_ledger(character_id, created_at, id)
        """
    )
