"""Persist the source, frozen decisions and outcome separately from the legacy win/loss flag."""


def apply(connection):
    connection.execute("""
        CREATE TABLE battle_context (
            battle_id INTEGER PRIMARY KEY REFERENCES battle_sessions(id) ON DELETE CASCADE,
            source_json TEXT NOT NULL,
            strategy_json TEXT NOT NULL,
            runtime_json TEXT NOT NULL DEFAULT '{}',
            outcome TEXT CHECK(outcome IN ('fled', 'lost', 'won'))
        )
    """)
    # Old fights have no adventure source and can never award an exploration prize.
    connection.execute("""
        INSERT INTO battle_context(battle_id,source_json,strategy_json,outcome)
        SELECT b.id, '{"kind":"practice"}',
               json_object('tactic_id', COALESCE(s.tactic_id, 'balanced'), 'version', 'basic-1'),
               NULLIF(b.status, 'active')
          FROM battle_sessions b LEFT JOIN game_states s ON s.character_id=b.character_id
    """)
