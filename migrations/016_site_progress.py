"""Permanent exploration tracks do not derive progress from historical log volume."""


def apply(connection):
    connection.execute("""
        CREATE TABLE site_progress (
            character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            site_id TEXT NOT NULL,
            progress INTEGER NOT NULL CHECK(progress BETWEEN 0 AND 100),
            discovered_at TEXT NOT NULL,
            first_complete_event_id TEXT,
            version INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (character_id, site_id),
            CHECK ((progress = 100) = (first_complete_event_id IS NOT NULL))
        )
    """)
    connection.execute("""
        CREATE TABLE site_progress_events (
            character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            event_id TEXT NOT NULL,
            site_id TEXT NOT NULL,
            progress_before INTEGER NOT NULL,
            progress_after INTEGER NOT NULL,
            first_completion INTEGER NOT NULL CHECK(first_completion IN (0, 1)),
            PRIMARY KEY (character_id, event_id),
            FOREIGN KEY (character_id, site_id) REFERENCES site_progress(character_id, site_id) ON DELETE CASCADE
        )
    """)
    connection.execute("""
        CREATE UNIQUE INDEX site_first_once ON site_progress_events(character_id, site_id)
        WHERE first_completion = 1
    """)
