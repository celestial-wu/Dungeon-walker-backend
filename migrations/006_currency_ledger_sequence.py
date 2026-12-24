"""Add a stable insertion sequence for currency-ledger pagination."""

from __future__ import annotations

import sqlite3


def apply(connection: sqlite3.Connection) -> None:
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(currency_ledger)")}
    if "sequence" not in columns:
        connection.execute("ALTER TABLE currency_ledger ADD COLUMN sequence INTEGER")
        connection.execute("UPDATE currency_ledger SET sequence = rowid WHERE sequence IS NULL")
    connection.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_currency_ledger_sequence
        ON currency_ledger(sequence)
        """
    )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_currency_ledger_character_sequence
        ON currency_ledger(character_id, sequence DESC)
        """
    )
