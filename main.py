"""Application entrypoint kept small for compatibility with existing commands and tests."""

from __future__ import annotations

try:
    from .app_factory import create_app
    from .auth import current_user, login_required
    from .character_rules import (
        ability_modifier,
        calculate_derived,
        proficiency_bonus,
        validate_ability_generation,
        validate_and_build,
        validate_background_boosts,
        validate_choices,
        validate_class_feature_selections,
    )
    from .config import CATALOG, MAX_CHARACTERS_PER_USER
    from .db import connect_db as _connect_db, init_db as _init_db
    from .serializers import character_card, serialize_character, serialize_user
except ImportError:
    from app_factory import create_app
    from auth import current_user, login_required
    from character_rules import (
        ability_modifier,
        calculate_derived,
        proficiency_bonus,
        validate_ability_generation,
        validate_and_build,
        validate_background_boosts,
        validate_choices,
        validate_class_feature_selections,
    )
    from config import CATALOG, MAX_CHARACTERS_PER_USER
    from db import connect_db as _connect_db, init_db as _init_db
    from serializers import character_card, serialize_character, serialize_user


app = create_app()


def connect_db():
    """Compatibility wrapper used by the existing test suite and scripts."""
    return _connect_db(app)


def init_db() -> None:
    """Initialize the configured database, preserving the old public API."""
    _init_db(app)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
