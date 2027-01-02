"""Durable server-clock activities. One owner, one active run, one outcome per round."""


def apply(connection):
    connection.execute("""
        CREATE TABLE adventure_runs (
            run_id TEXT PRIMARY KEY,
            character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK(kind IN ('explore','income')),
            target_id TEXT NOT NULL,
            location_id TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('waiting','battle','completed','stopped')),
            round_no INTEGER NOT NULL CHECK(round_no > 0),
            round_limit INTEGER NOT NULL CHECK(round_limit >= round_no),
            due_at INTEGER NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            overdue_count INTEGER NOT NULL DEFAULT 0,
            stop_reason TEXT,
            snapshot_json TEXT NOT NULL,
            policy_json TEXT NOT NULL,
            started_at INTEGER NOT NULL,
            ended_at INTEGER,
            CHECK ((status IN ('waiting','battle')) = (ended_at IS NULL))
        )
    """)
    connection.execute("""
        CREATE UNIQUE INDEX idx_adventure_busy ON adventure_runs(character_id) WHERE ended_at IS NULL
    """)
    connection.execute("CREATE INDEX idx_adventure_history ON adventure_runs(character_id, started_at DESC)")
    connection.execute("""
        CREATE TABLE adventure_rounds (
            run_id TEXT NOT NULL REFERENCES adventure_runs(run_id) ON DELETE CASCADE,
            round_no INTEGER NOT NULL,
            due_at INTEGER NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('waiting','battle','settled','cancelled','fled','lost')),
            battle_id INTEGER UNIQUE REFERENCES battle_sessions(id),
            event_id TEXT UNIQUE,
            result_json TEXT,
            PRIMARY KEY(run_id, round_no)
        )
    """)
    connection.execute("""
        ALTER TABLE game_states ADD COLUMN active_run_id TEXT REFERENCES adventure_runs(run_id) ON DELETE SET NULL
    """)
