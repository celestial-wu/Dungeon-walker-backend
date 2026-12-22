"""Apply trusted game awards to saved characters.

This is an internal service for future server-side game settlement, not a
player-facing XP-award API.
"""

from __future__ import annotations

import json
import sqlite3

try:
    from .character_rules import recalculate_stats
    from .progression import experience_cap_for_level, level_for_experience
    from .serializers import serialize_character
except ImportError:
    from character_rules import recalculate_stats
    from progression import experience_cap_for_level, level_for_experience
    from serializers import serialize_character


def award_experience(connection: sqlite3.Connection, character_id: str, amount: int) -> dict:
    """Apply a positive server-determined reward and persist level-up changes.

    Call with a fresh database connection. The immediate transaction prevents
    concurrent rewards from overwriting XP or resulting level updates.
    """
    if type(amount) is not int or amount <= 0:
        raise ValueError("经验奖励必须是正整数")

    connection.execute("BEGIN IMMEDIATE")
    row = connection.execute(
        "SELECT * FROM characters WHERE id = ?", (character_id,)
    ).fetchone()
    if row is None:
        connection.rollback()
        raise LookupError("角色不存在")

    cap = experience_cap_for_level()
    total = row["experience_points"] + amount
    if cap is not None:
        total = min(total, cap)
    level = level_for_experience(total)
    character = serialize_character(row)
    derived = character["derived"]

    if level > row["level"]:
        character["level"] = level
        updated_derived = recalculate_stats(character)
        old_hp = derived.get("hit_points") or {}
        new_hp = updated_derived.get("hit_points") or {}
        if old_hp.get("maximum") is not None and new_hp.get("maximum") is not None:
            hp_gain = new_hp["maximum"] - old_hp["maximum"]
            new_hp["current"] = min(
                new_hp["maximum"],
                old_hp.get("current", old_hp["maximum"]) + hp_gain,
            )
            new_hp["temporary"] = old_hp.get("temporary", 0)
        derived = updated_derived

    connection.execute(
        "UPDATE characters SET experience_points = ?, level = ?, derived_stats_json = ? WHERE id = ?",
        (total, level, json.dumps(derived, ensure_ascii=False), character_id),
    )
    updated_row = connection.execute(
        "SELECT * FROM characters WHERE id = ?", (character_id,)
    ).fetchone()
    connection.commit()
    return serialize_character(updated_row)
