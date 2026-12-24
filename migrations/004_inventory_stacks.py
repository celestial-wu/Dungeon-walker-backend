"""Create persistent, character-owned item stacks."""

from __future__ import annotations

import sqlite3


def apply(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS inventory_stacks (
            id TEXT PRIMARY KEY,
            character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            container_id TEXT NOT NULL DEFAULT 'inventory',
            item_id TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            slot_index INTEGER NOT NULL DEFAULT 0,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (character_id, container_id, item_id, metadata_json)
        )
        """
    )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_inventory_character_container_slot
        ON inventory_stacks(character_id, container_id, slot_index, id)
        """
    )
