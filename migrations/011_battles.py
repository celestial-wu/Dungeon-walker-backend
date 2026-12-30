"""Persist single-player combat and its ordered, append-only action history."""

import sqlite3


def apply(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE battle_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            encounter_id TEXT NOT NULL,
            encounter_version TEXT NOT NULL,
            location_id TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('active', 'won', 'lost')),
            round_no INTEGER NOT NULL CHECK (round_no > 0),
            turn TEXT CHECK (turn IN ('player', 'npc')),
            version INTEGER NOT NULL CHECK (version > 0),
            created_at TEXT NOT NULL,
            ended_at TEXT,
            CHECK ((status = 'active') = (turn IS NOT NULL)),
            CHECK ((status = 'active') = (ended_at IS NULL))
        )
    """)
    connection.execute("""
        CREATE UNIQUE INDEX idx_battle_active ON battle_sessions(character_id) WHERE status = 'active'
    """)
    connection.execute("CREATE INDEX idx_battle_history ON battle_sessions(character_id, id DESC)")
    connection.execute("""
        CREATE TABLE battle_participants (
            battle_id INTEGER NOT NULL REFERENCES battle_sessions(id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK (role IN ('player', 'npc')),
            name TEXT NOT NULL,
            hp_maximum INTEGER NOT NULL CHECK (hp_maximum > 0),
            hp_current INTEGER NOT NULL CHECK (hp_current BETWEEN 0 AND hp_maximum),
            hp_temporary INTEGER NOT NULL CHECK (hp_temporary >= 0),
            armor_class INTEGER NOT NULL,
            attack_bonus INTEGER NOT NULL,
            damage_die INTEGER NOT NULL CHECK (damage_die >= 2),
            damage_type TEXT NOT NULL,
            resistant INTEGER NOT NULL CHECK (resistant IN (0, 1)),
            PRIMARY KEY (battle_id, role)
        )
    """)
    connection.execute("""
        CREATE TABLE battle_events (
            battle_id INTEGER NOT NULL REFERENCES battle_sessions(id) ON DELETE CASCADE,
            version INTEGER NOT NULL,
            action_event_id TEXT NOT NULL UNIQUE,
            action TEXT NOT NULL,
            detail_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (battle_id, version)
        )
    """)
    connection.execute("""
        ALTER TABLE game_states ADD COLUMN active_battle_id INTEGER REFERENCES battle_sessions(id)
            ON DELETE SET NULL
    """)
