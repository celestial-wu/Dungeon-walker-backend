"""Authoritative adventure state loading and serialization."""

from __future__ import annotations

import json
import sqlite3

try:
    from .db import utc_now
    from .game_catalog import TRAVEL_LOCATIONS
except ImportError:
    from db import utc_now
    from game_catalog import TRAVEL_LOCATIONS


LOCATION_NAMES = {location_id: data["name"] for location_id, data in TRAVEL_LOCATIONS.items()}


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
    connection.execute(
        """
        INSERT OR IGNORE INTO game_states
        (character_id, hp_current, created_at, updated_at)
        VALUES (?, ?, ?, ?)
        """,
        (character["id"], initial_hp, now, now),
    )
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


def serialize_game_state(character, state: sqlite3.Row, inventory=(), currency_copper: int = 0) -> dict:
    derived = json.loads(character["derived_stats_json"])
    maximum = int((derived.get("hit_points") or {}).get("maximum", state["hp_current"]))
    return {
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
        "currency": {"copper_total": currency_copper},
        "tactic_id": state["tactic_id"],
        "location": {
            "id": state["current_location_id"],
            "name": LOCATION_NAMES.get(state["current_location_id"], state["current_location_id"]),
        },
        "time_of_day": state["time_of_day"],
        "inventory": [
            {
                "id": stack["id"],
                "container_id": stack["container_id"],
                "item_id": stack["item_id"],
                "quantity": stack["quantity"],
                "slot_index": stack["slot_index"],
                "metadata": json.loads(stack["metadata_json"]),
            }
            for stack in inventory
        ],
    }


def state_with_hp_maximum(character, state: sqlite3.Row) -> dict:
    """Add the derived HP maximum to a state used by action services."""
    derived = json.loads(character["derived_stats_json"])
    maximum = int((derived.get("hit_points") or {}).get("maximum", state["hp_current"]))
    values = {key: state[key] for key in state.keys()}
    values["hp_maximum"] = maximum
    return values
