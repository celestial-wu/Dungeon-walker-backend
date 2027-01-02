"""One durable destination per recipient and reward line, even when the bag is full."""


def apply(connection):
    connection.execute("""
        CREATE TABLE reward_deliveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            delivery_id TEXT NOT NULL UNIQUE,
            character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            source_event_id TEXT NOT NULL,
            line_no INTEGER NOT NULL CHECK(line_no >= 0),
            item_id TEXT NOT NULL,
            name TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK(quantity > 0),
            destination TEXT NOT NULL CHECK(destination IN ('inventory', 'mail', 'pending')),
            mail_id INTEGER UNIQUE REFERENCES mail_messages(id),
            created_at TEXT NOT NULL,
            claimed_at TEXT,
            claim_event_id TEXT,
            receipt_json TEXT NOT NULL,
            UNIQUE (character_id, source_event_id, line_no),
            CHECK ((destination = 'mail') = (mail_id IS NOT NULL)),
            CHECK ((claimed_at IS NULL) = (claim_event_id IS NULL))
        )
    """)
    connection.execute("""
        CREATE INDEX idx_open_deliveries ON reward_deliveries(character_id, destination, id)
        WHERE claimed_at IS NULL
    """)
    connection.execute("""
        CREATE TRIGGER reward_mail_claimed AFTER UPDATE OF claimed_at ON mail_messages
        WHEN NEW.claimed_at IS NOT NULL AND OLD.claimed_at IS NULL
        BEGIN
            UPDATE reward_deliveries SET claimed_at = NEW.claimed_at, claim_event_id = NEW.claim_event_id
            WHERE mail_id = NEW.id AND character_id = NEW.character_id AND claimed_at IS NULL;
        END
    """)
