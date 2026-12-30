"""Persist small parties, membership requests, and lifecycle events."""

import sqlite3


def apply(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE parties (
            id TEXT PRIMARY KEY,
            captain_character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            status TEXT NOT NULL CHECK (status IN ('active', 'dissolved')),
            version INTEGER NOT NULL CHECK (version > 0),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            dissolved_at TEXT,
            CHECK ((status = 'dissolved') = (dissolved_at IS NOT NULL))
        )
    """)
    connection.execute("""
        CREATE TABLE party_members (
            party_id TEXT NOT NULL REFERENCES parties(id) ON DELETE CASCADE,
            character_id TEXT NOT NULL UNIQUE REFERENCES characters(id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK (role IN ('captain', 'member')),
            joined_at TEXT NOT NULL,
            PRIMARY KEY (party_id, character_id)
        )
    """)
    connection.execute("CREATE INDEX idx_party_members_party ON party_members(party_id, joined_at, character_id)")
    connection.execute("""
        CREATE UNIQUE INDEX idx_party_one_captain
        ON party_members(party_id) WHERE role = 'captain'
    """)
    connection.execute("""
        CREATE TRIGGER party_members_maximum_insert
        BEFORE INSERT ON party_members
        WHEN (SELECT status FROM parties WHERE id = NEW.party_id) != 'active'
          OR (SELECT COUNT(*) FROM party_members WHERE party_id = NEW.party_id) >= 4
        BEGIN
            SELECT RAISE(ABORT, 'party is inactive or full');
        END
    """)
    connection.execute("""
        CREATE TABLE party_requests (
            id TEXT PRIMARY KEY,
            party_id TEXT NOT NULL REFERENCES parties(id) ON DELETE CASCADE,
            request_type TEXT NOT NULL CHECK (request_type IN ('invitation', 'application')),
            requester_character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            target_character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            status TEXT NOT NULL CHECK (status IN ('pending', 'accepted', 'rejected', 'cancelled')),
            created_at TEXT NOT NULL,
            resolved_at TEXT,
            CHECK (requester_character_id != target_character_id),
            CHECK ((status = 'pending') = (resolved_at IS NULL))
        )
    """)
    connection.execute("""
        CREATE UNIQUE INDEX idx_party_request_pending_duplicate
        ON party_requests(party_id, request_type, requester_character_id, target_character_id)
        WHERE status = 'pending'
    """)
    connection.execute("CREATE INDEX idx_party_requests_target ON party_requests(target_character_id, status, created_at)")
    connection.execute("CREATE INDEX idx_party_requests_requester ON party_requests(requester_character_id, status, created_at)")
    connection.execute("""
        CREATE TABLE party_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            party_id TEXT NOT NULL REFERENCES parties(id) ON DELETE CASCADE,
            event_type TEXT NOT NULL,
            actor_character_id TEXT REFERENCES characters(id) ON DELETE SET NULL,
            target_character_id TEXT REFERENCES characters(id) ON DELETE SET NULL,
            detail_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        )
    """)
    connection.execute("CREATE INDEX idx_party_events_party ON party_events(party_id, id)")
    connection.execute("""
        CREATE TABLE party_action_requests (
            character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            idempotency_key TEXT NOT NULL,
            request_hash TEXT NOT NULL,
            response_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (character_id, idempotency_key)
        )
    """)
