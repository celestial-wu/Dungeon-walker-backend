"""Character inbox with immutable deliveries and a single claim per message."""

import sqlite3


def apply(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE mail_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            delivery_id TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            copper INTEGER NOT NULL CHECK (copper >= 0),
            created_at TEXT NOT NULL,
            read_at TEXT,
            claimed_at TEXT,
            claim_event_id TEXT UNIQUE,
            deleted_at TEXT,
            UNIQUE (character_id, delivery_id),
            CHECK ((claimed_at IS NULL) = (claim_event_id IS NULL)),
            CHECK (claimed_at IS NULL OR read_at IS NOT NULL)
        )
    """)
    connection.execute("""
        CREATE INDEX idx_mail_inbox ON mail_messages(character_id, id DESC)
        WHERE deleted_at IS NULL
    """)
    connection.execute("""
        CREATE INDEX idx_mail_unread ON mail_messages(character_id)
        WHERE deleted_at IS NULL AND read_at IS NULL
    """)
    connection.execute("""
        CREATE TABLE mail_items (
            mail_id INTEGER NOT NULL REFERENCES mail_messages(id) ON DELETE CASCADE,
            item_id TEXT NOT NULL,
            name TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            PRIMARY KEY (mail_id, item_id)
        )
    """)
