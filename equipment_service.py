"""Equipment slots reserve one owned item and feed the character rules engine."""

from __future__ import annotations

import json
import sqlite3

try:
    from .character_rules import recalculate_stats
    from .config import CATALOG
    from .db import utc_now
    from .game_catalog import EQUIPMENT_RULES, ITEM_CATALOG
    from .game_errors import GameActionError, validate_intent
    from .serializers import serialize_character
except ImportError:
    from character_rules import recalculate_stats
    from config import CATALOG
    from db import utc_now
    from game_catalog import EQUIPMENT_RULES, ITEM_CATALOG
    from game_errors import GameActionError, validate_intent
    from serializers import serialize_character


def equipment_rule(item_id: str) -> dict | None:
    if item_id not in ITEM_CATALOG or item_id not in EQUIPMENT_RULES:
        return None
    rule = EQUIPMENT_RULES[item_id]
    if rule == {"slot_id": "shield"}:
        return rule
    if (isinstance(rule, dict) and set(rule) == {"slot_id", "armor_id"}
            and rule["slot_id"] == "armor" and isinstance(rule["armor_id"], str)
            and rule["armor_id"] in CATALOG["equipment"] and rule["armor_id"] != "unarmored"):
        return rule
    raise GameActionError("INTERNAL_ERROR", "装备配置异常", 500)


def load_equipment(connection: sqlite3.Connection, character_id: str) -> dict:
    rows = connection.execute("""
        SELECT e.slot_id, e.armor_id, s.id, s.item_id
        FROM character_equipment AS e
        JOIN inventory_stacks AS s ON s.id = e.inventory_stack_id
        WHERE e.character_id = ?
    """, (character_id,))
    return {
        row["slot_id"]: {
            "stack_id": row["id"], "item_id": row["item_id"],
            "name": ITEM_CATALOG.get(row["item_id"], {}).get("name", row["item_id"]),
            "armor_id": row["armor_id"],
        }
        for row in rows
    }


def equipped_stats(connection: sqlite3.Connection, character_id: str) -> dict:
    slots = load_equipment(connection, character_id)
    return {"armor_id": slots.get("armor", {}).get("armor_id", "unarmored"), "shield": "shield" in slots}


def change_equipment(connection, character, state, action: str, payload: dict) -> dict:
    equip = action == "equipment.equip"
    validate_intent(payload, "slot_id", *(["stack_id"] if equip else []))
    slot = payload["slot_id"]
    if slot not in ("armor", "shield"):
        raise GameActionError("VALIDATION_FAILED", "不支持该装备位置", 422)
    character_id = character["id"]
    slots = load_equipment(connection, character_id)
    saved = serialize_character(character)
    now = utc_now()
    if equip:
        stack_id = payload["stack_id"]
        stack = connection.execute("""
            SELECT item_id FROM inventory_stacks
            WHERE id = ? AND character_id = ? AND container_id = 'inventory'
        """, (stack_id, character_id)).fetchone()
        if not stack:
            raise GameActionError("CONTENT_NOT_FOUND", "背包物品堆叠不存在", 404)
        item_id = stack["item_id"]
        rule = equipment_rule(item_id)
        if not rule or rule["slot_id"] != slot:
            raise GameActionError("ACTION_NOT_ALLOWED", "物品与装备位置不匹配", 409)
        if slot in slots or any(entry["stack_id"] == stack_id for entry in slots.values()):
            raise GameActionError("ACTION_NOT_ALLOWED", "请先卸下已装备的物品", 409)
        armor_id = rule.get("armor_id")
        derived = saved["derived"]
        if slot == "armor":
            trained = CATALOG["equipment"][armor_id]["category"] in derived["armor_training"]
        else:
            trained = derived["shield_training"]
        if not trained:
            raise GameActionError("ACTION_NOT_ALLOWED", "角色缺少所需的装备训练", 409)
        connection.execute("""
            INSERT INTO character_equipment
                (character_id, slot_id, inventory_stack_id, armor_id, updated_at)
            VALUES (?, ?, ?, ?, ?)
        """, (character_id, slot, stack_id, armor_id, now))
    else:
        if slot not in slots:
            raise GameActionError("ACTION_NOT_ALLOWED", "该位置没有装备", 409)
        item_id = slots[slot]["item_id"]
        stack_id = slots[slot]["stack_id"]
        connection.execute(
            "DELETE FROM character_equipment WHERE character_id = ? AND slot_id = ?",
            (character_id, slot),
        )

    # Adventure HP can differ from the creation snapshot after damage or rest.
    saved["derived"]["hit_points"].update(current=state["hp_current"], temporary=state["hp_temporary"])
    derived = recalculate_stats(saved, equipment=equipped_stats(connection, character_id))
    connection.execute(
        "UPDATE characters SET derived_stats_json = ? WHERE id = ?",
        (json.dumps(derived, ensure_ascii=False), character_id),
    )
    hp = derived["hit_points"]["current"]
    connection.execute("""
        UPDATE game_states SET hp_current = ?, state_version = state_version + 1, updated_at = ?
        WHERE character_id = ?
    """, (hp, now, character_id))
    name = ITEM_CATALOG.get(item_id, {}).get("name", item_id)
    return {
        "slot_id": slot, "stack_id": stack_id, "item_id": item_id,
        "armor_class": derived["armor_class"], "hp_current": hp,
        "message": f"你{'装备' if equip else '卸下'}了{name}，护甲等级为 {derived['armor_class']}。",
    }
