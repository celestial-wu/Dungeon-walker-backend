"""Resource expenditure and typed effect clocks are independent of character build JSON."""


def apply(connection):
    connection.execute("""
        CREATE TABLE character_resources (
            character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            resource_id TEXT NOT NULL,
            spent INTEGER NOT NULL DEFAULT 0 CHECK(spent >= 0),
            updated_at TEXT NOT NULL,
            PRIMARY KEY(character_id, resource_id)
        )
    """)
    connection.execute("""
        CREATE TABLE active_effects (
            character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
            effect_id TEXT NOT NULL,
            source_id TEXT NOT NULL,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            tick_on TEXT NOT NULL CHECK(tick_on IN ('battle','explore','short','long')),
            remaining INTEGER NOT NULL CHECK(remaining > 0),
            damage INTEGER NOT NULL DEFAULT 0 CHECK(damage >= 0),
            PRIMARY KEY(character_id, effect_id)
        )
    """)
