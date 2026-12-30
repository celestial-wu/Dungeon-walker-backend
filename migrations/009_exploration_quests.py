"""Keep accepted exploration quests independent of future catalog edits."""

import sqlite3


def apply(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE quest_instances (
            character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            quest_id TEXT NOT NULL,
            definition_version TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            reward_copper INTEGER NOT NULL CHECK (reward_copper > 0),
            status TEXT NOT NULL CHECK (status IN ('active', 'complete', 'claimed')),
            accepted_at TEXT NOT NULL,
            completed_at TEXT,
            claimed_at TEXT,
            claim_event_id TEXT UNIQUE,
            PRIMARY KEY (character_id, quest_id),
            CHECK ((status = 'active') = (completed_at IS NULL)),
            CHECK ((status = 'claimed') = (claimed_at IS NOT NULL)),
            CHECK ((status = 'claimed') = (claim_event_id IS NOT NULL))
        )
    """)
    connection.execute("""
        CREATE TABLE quest_objectives (
            character_id TEXT NOT NULL,
            quest_id TEXT NOT NULL,
            objective_id TEXT NOT NULL,
            location_id TEXT NOT NULL,
            location_name TEXT NOT NULL,
            required INTEGER NOT NULL CHECK (required > 0),
            progress INTEGER NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND required),
            PRIMARY KEY (character_id, quest_id, objective_id),
            FOREIGN KEY (character_id, quest_id)
                REFERENCES quest_instances(character_id, quest_id) ON DELETE CASCADE
        )
    """)
    connection.execute("""
        CREATE INDEX idx_quest_pending_location ON quest_objectives(character_id, location_id)
        WHERE progress < required
    """)
    connection.execute("""
        CREATE TABLE quest_progress_events (
            character_id TEXT NOT NULL,
            quest_id TEXT NOT NULL,
            objective_id TEXT NOT NULL,
            event_id TEXT NOT NULL,
            PRIMARY KEY (character_id, quest_id, objective_id, event_id),
            FOREIGN KEY (character_id, quest_id, objective_id)
                REFERENCES quest_objectives(character_id, quest_id, objective_id) ON DELETE CASCADE
        )
    """)
