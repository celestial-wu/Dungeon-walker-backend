"""Persist shared party quests, locked participants, and per-character claims."""

import sqlite3


def apply(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE party_quest_instances (
            id TEXT PRIMARY KEY,
            party_id TEXT NOT NULL REFERENCES parties(id) ON DELETE CASCADE,
            quest_id TEXT NOT NULL,
            definition_version TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            task_item_id TEXT NOT NULL,
            reward_copper INTEGER NOT NULL CHECK (reward_copper > 0),
            status TEXT NOT NULL CHECK (status IN ('active', 'complete', 'failed', 'cancelled')),
            started_by_character_id TEXT REFERENCES characters(id) ON DELETE SET NULL,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            completed_at TEXT,
            CHECK ((status = 'active') = (ended_at IS NULL)),
            CHECK ((status = 'complete') = (completed_at IS NOT NULL))
        )
    """)
    connection.execute("""
        CREATE UNIQUE INDEX idx_party_quest_one_active_per_party
        ON party_quest_instances(party_id) WHERE status = 'active'
    """)
    connection.execute("""
        CREATE INDEX idx_party_quest_party_history
        ON party_quest_instances(party_id, started_at, id)
    """)
    connection.execute("""
        CREATE TABLE party_quest_objectives (
            party_quest_id TEXT NOT NULL REFERENCES party_quest_instances(id) ON DELETE CASCADE,
            objective_id TEXT NOT NULL,
            location_id TEXT NOT NULL,
            location_name TEXT NOT NULL,
            required INTEGER NOT NULL CHECK (required > 0),
            progress INTEGER NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND required),
            PRIMARY KEY (party_quest_id, objective_id)
        )
    """)
    connection.execute("""
        CREATE INDEX idx_party_quest_objectives_pending_location
        ON party_quest_objectives(location_id, party_quest_id) WHERE progress < required
    """)
    connection.execute("""
        CREATE TABLE party_quest_members (
            party_quest_id TEXT NOT NULL REFERENCES party_quest_instances(id) ON DELETE CASCADE,
            character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            joined_at TEXT NOT NULL,
            left_at TEXT,
            reward_eligible INTEGER NOT NULL DEFAULT 1 CHECK (reward_eligible IN (0, 1)),
            claimed_at TEXT,
            claim_event_id TEXT UNIQUE,
            PRIMARY KEY (party_quest_id, character_id),
            CHECK ((claimed_at IS NULL) = (claim_event_id IS NULL))
        )
    """)
    connection.execute("""
        CREATE INDEX idx_party_quest_members_character
        ON party_quest_members(character_id, left_at, party_quest_id)
    """)
    connection.execute("""
        CREATE TABLE party_quest_progress_events (
            party_quest_id TEXT NOT NULL,
            objective_id TEXT NOT NULL,
            event_id TEXT NOT NULL,
            PRIMARY KEY (party_quest_id, objective_id, event_id),
            FOREIGN KEY (party_quest_id, objective_id)
                REFERENCES party_quest_objectives(party_quest_id, objective_id) ON DELETE CASCADE
        )
    """)
