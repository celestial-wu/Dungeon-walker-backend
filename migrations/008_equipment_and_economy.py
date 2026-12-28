"""Persist equipped stacks, limited purchases and explicit coin exchanges."""

import sqlite3


def apply(connection: sqlite3.Connection) -> None:
    # Include the owner and container in the FK so an equipped stack cannot
    # leave the backpack, even through a whole-stack bank transfer.
    connection.execute("""
        CREATE UNIQUE INDEX idx_stack_owner_container
        ON inventory_stacks(character_id, container_id, id)
    """)
    connection.execute("""
        CREATE TABLE character_equipment (
            character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            slot_id TEXT NOT NULL CHECK (slot_id IN ('armor', 'shield')),
            inventory_stack_id TEXT NOT NULL UNIQUE,
            container_id TEXT NOT NULL DEFAULT 'inventory' CHECK (container_id = 'inventory'),
            armor_id TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (character_id, slot_id),
            CHECK ((slot_id = 'armor') = (armor_id IS NOT NULL)),
            FOREIGN KEY (character_id, container_id, inventory_stack_id)
                REFERENCES inventory_stacks(character_id, container_id, id)
        )
    """)
    # Deleting a character must not put purchased goods back into global stock.
    connection.execute("""
        CREATE TABLE shop_purchases (
            action_event_id TEXT PRIMARY KEY,
            offer_id TEXT NOT NULL,
            character_id TEXT REFERENCES characters(id) ON DELETE SET NULL,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            created_at TEXT NOT NULL
        )
    """)
    connection.execute("""
        CREATE INDEX idx_purchases_offer_character ON shop_purchases(offer_id, character_id)
    """)
    connection.execute("""
        CREATE TABLE wallet_denominations (
            character_id TEXT PRIMARY KEY REFERENCES character_wallets(character_id) ON DELETE CASCADE,
            gold INTEGER NOT NULL CHECK (gold >= 0),
            silver INTEGER NOT NULL CHECK (silver >= 0),
            gold_copper INTEGER NOT NULL CHECK (gold_copper > silver_copper),
            silver_copper INTEGER NOT NULL CHECK (silver_copper > 1)
        )
    """)
