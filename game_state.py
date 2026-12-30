"""Authoritative adventure state loading and serialization."""

from __future__ import annotations

import json
import sqlite3

try:
    from .db import utc_now
    from .economy_service import grant_initial_assets
    from .equipment_service import equipment_rule
    from .game_catalog import ITEM_CATALOG, ITEM_CATALOG_VERSION, TRAVEL_LOCATIONS, item_heal_hp
    from .mail_service import deliver_initial_mail
except ImportError:
    from db import utc_now
    from economy_service import grant_initial_assets
    from equipment_service import equipment_rule
    from game_catalog import ITEM_CATALOG, ITEM_CATALOG_VERSION, TRAVEL_LOCATIONS, item_heal_hp
    from mail_service import deliver_initial_mail


MAX_JS_SAFE_INTEGER = 2**53 - 1


def load_owned_character(connection: sqlite3.Connection, character_id: str, owner_id: str):
    return connection.execute(
        "SELECT * FROM characters WHERE id = ? AND owner_id = ?",
        (character_id, owner_id),
    ).fetchone()


def ensure_game_state(connection: sqlite3.Connection, character) -> sqlite3.Row:
    derived = json.loads(character["derived_stats_json"])
    hit_points = derived.get("hit_points") or {}
    initial_hp = int(hit_points.get("current", hit_points.get("maximum", 1)))
    now = utc_now()
    inserted = connection.execute(
        """
        INSERT OR IGNORE INTO game_states
        (character_id, hp_current, created_at, updated_at)
        VALUES (?, ?, ?, ?)
        """,
        (character["id"], initial_hp, now, now),
    )
    if inserted.rowcount:
        grant_initial_assets(connection, character["id"])
        deliver_initial_mail(connection, character["id"])
    return connection.execute(
        "SELECT * FROM game_states WHERE character_id = ?",
        (character["id"],),
    ).fetchone()


def serialize_log(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "event_id": row["event_id"],
        "event_type": row["event_type"],
        "message": row["message"],
        "detail": json.loads(row["detail_json"]),
        "location_id": row["location_id"],
        "created_at": row["created_at"],
    }


def load_owned_inventory_summary(
    connection: sqlite3.Connection, character_id: str, owner_id: str,
) -> sqlite3.Row | None:
    """Mirror the initial state and wallet defaults without creating either row."""
    return connection.execute(
        """
        SELECT COALESCE(s.state_version, 1) AS state_version,
               COALESCE(w.copper_total, 0) AS copper_total,
               (SELECT COUNT(*) FROM inventory_stacks
                WHERE character_id = c.id AND container_id = 'inventory') AS total_stacks
        FROM characters AS c
        LEFT JOIN game_states AS s ON s.character_id = c.id
        LEFT JOIN character_wallets AS w ON w.character_id = c.id
        WHERE c.id = ? AND c.owner_id = ?
        """,
        (character_id, owner_id),
    ).fetchone()


def load_container_stacks(
    connection: sqlite3.Connection,
    character_id: str,
    container_id: str,
    *,
    after: tuple[int, str] | None = None,
    limit: int = -1,
) -> list[sqlite3.Row]:
    """Use the same ordering for a character container and its pages."""
    params: list[object] = [character_id, container_id]
    cursor_clause = ""
    if after is not None:
        cursor_clause = "AND (slot_index, id) > (?, ?)"
        params.extend(after)
    params.append(limit)
    return connection.execute(
        f"""
        SELECT id, container_id, item_id, quantity, slot_index, metadata_json,
               (SELECT slot_id FROM character_equipment WHERE inventory_stack_id = inventory_stacks.id)
                   AS equipped_slot
        FROM inventory_stacks
        WHERE character_id = ? AND container_id = ? {cursor_clause}
        ORDER BY slot_index, id
        LIMIT ?
        """,
        params,
    ).fetchall()


def load_inventory_stacks(
    connection: sqlite3.Connection,
    character_id: str,
    *,
    after: tuple[int, str] | None = None,
    limit: int = -1,
) -> list[sqlite3.Row]:
    """Use the same ordering for the full state and individual inventory pages."""
    return load_container_stacks(
        connection,
        character_id,
        "inventory",
        after=after,
        limit=limit,
    )


def serialize_currency(copper_total: int, denominations=None) -> dict:
    # Preserve the numeric API and give browsers exact digits for large SQLite integers.
    currency = {"copper_total": copper_total, **(denominations or {})}
    for field, amount in list(currency.items()):
        if amount > MAX_JS_SAFE_INTEGER:
            currency[field + "_text"] = str(amount)
    return currency


def _item_display(definition: dict) -> dict:
    """Expose only display fields, even when rules are added to the catalog."""
    return {"name": definition["name"], "type": definition["type"]}


def serialize_item_catalog() -> dict:
    return {
        "catalog_version": ITEM_CATALOG_VERSION,
        "items": {item_id: _item_display(item) for item_id, item in ITEM_CATALOG.items()},
    }


def serialize_inventory_stack(stack: sqlite3.Row) -> dict:
    item = {
        "id": stack["id"],
        "container_id": stack["container_id"],
        "item_id": stack["item_id"],
        "quantity": stack["quantity"],
        "slot_index": stack["slot_index"],
        "metadata": json.loads(stack["metadata_json"]),
    }
    definition = ITEM_CATALOG.get(stack["item_id"])
    if definition is not None:
        item["display"] = _item_display(definition)
    if stack["container_id"] == "inventory":
        if stack["equipped_slot"]:
            item["equipped_slot"] = stack["equipped_slot"]
        elif (rule := equipment_rule(stack["item_id"])):
            item["equip_slot"] = rule["slot_id"]
        heal_hp = item_heal_hp(stack["item_id"])
        if heal_hp is not None:
            item["use"] = {"heal_hp": heal_hp}
    if stack["quantity"] > MAX_JS_SAFE_INTEGER:
        item["quantity_text"] = str(stack["quantity"])
    return item


def serialize_game_state(character, state: sqlite3.Row, inventory=(), currency_copper: int = 0, *,
                         denominations=None, equipment=None) -> dict:
    derived = json.loads(character["derived_stats_json"])
    location_id = state["current_location_id"]
    maximum = int((derived.get("hit_points") or {}).get("maximum", state["hp_current"]))
    snapshot = {
        "version": state["state_version"],
        "character": {
            "id": character["id"],
            "name": character["name"],
            "level": character["level"],
            "experience_points": character["experience_points"],
        },
        "hp": {
            "current": state["hp_current"],
            "maximum": maximum,
            "temporary": state["hp_temporary"],
        },
        "injuries": state["injuries"],
        "currency": serialize_currency(currency_copper, denominations),
        "equipment": equipment or {},
        "armor_class": derived.get("armor_class"),
        "tactic_id": state["tactic_id"],
        "location": {
            "id": location_id,
            "name": TRAVEL_LOCATIONS.get(location_id, {}).get("name", location_id),
        },
        "time_of_day": state["time_of_day"],
    }
    if "active_battle_id" in state.keys() and state["active_battle_id"] is not None:
        snapshot["active_battle_id"] = str(state["active_battle_id"])
    if inventory is not None:
        snapshot["inventory"] = [serialize_inventory_stack(stack) for stack in inventory]
    return snapshot


def state_with_hp_maximum(character, state: sqlite3.Row) -> dict:
    """Add the derived HP maximum to a state used by action services."""
    derived = json.loads(character["derived_stats_json"])
    maximum = int((derived.get("hit_points") or {}).get("maximum", state["hp_current"]))
    values = {key: state[key] for key in state.keys()}
    values["hp_maximum"] = maximum
    return values
