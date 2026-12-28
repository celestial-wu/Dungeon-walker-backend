"""Apply trusted game awards to saved characters.

This is an internal service for future server-side game settlement, not a
player-facing XP-award API.
"""

from __future__ import annotations

import json
import sqlite3

try:
    from .character_rules import recalculate_stats
    from .equipment_service import equipped_stats
    from .progression import experience_cap_for_level, level_for_experience
    from .serializers import serialize_character
except ImportError:
    from character_rules import recalculate_stats
    from equipment_service import equipped_stats
    from progression import experience_cap_for_level, level_for_experience
    from serializers import serialize_character


def award_experience(
    connection: sqlite3.Connection,
    character_id: str,
    amount: int,
    *,
    manage_transaction: bool = True,
) -> dict:
    """Apply a positive server-determined reward and persist level-up changes.

    The default call owns its immediate transaction. Game actions can pass
    ``manage_transaction=False`` to include the reward in their outer transaction.
    """
    if type(amount) is not int or amount <= 0:
        raise ValueError("经验奖励必须是正整数")

    if manage_transaction:
        connection.execute("BEGIN IMMEDIATE")
    try:
        row = connection.execute(
            "SELECT * FROM characters WHERE id = ?", (character_id,)
        ).fetchone()
        if row is None:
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
            updated_derived = recalculate_stats(character, equipment=equipped_stats(connection, character_id))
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
        if manage_transaction:
            connection.commit()
        return serialize_character(updated_row)
    except Exception:
        if manage_transaction:
            connection.rollback()
        raise
