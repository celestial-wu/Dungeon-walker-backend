"""Convert SQLite rows into JSON and template-friendly character data."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

try:
    from .config import CATALOG
    from .progression import experience_progress
except ImportError:
    from config import CATALOG
    from progression import experience_progress


def serialize_character(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"], "owner_id": row["owner_id"], "name": row["name"], "rule_set": row["rule_set"], "level": row["level"],
        "experience_points": row["experience_points"], "experience": experience_progress(row["experience_points"]),
        "species_id": row["species_id"], "lineage_id": row["lineage_id"], "class_id": row["class_id"], "subclass_id": row["subclass_id"],
        "background_id": row["background_id"],
        "base_ability_scores": json.loads(row["base_ability_scores_json"]), "final_ability_scores": json.loads(row["final_ability_scores_json"]),
        "choices": json.loads(row["choices_json"]), "derived": json.loads(row["derived_stats_json"]), "rules_snapshot": json.loads(row["rules_snapshot_json"]), "created_at": row["created_at"],
    }


def serialize_user(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if not row:
        return None
    return {"id": row["id"], "username": row["username"], "created_at": row["created_at"]}


def character_card(character: dict[str, Any]) -> dict[str, Any]:
    return {
        **character,
        "species_name": CATALOG.get("species", {}).get(character["species_id"], {}).get("name", character["species_id"]),
        "class_name": CATALOG.get("classes", {}).get(character["class_id"], {}).get("name", character["class_id"]),
        "background_name": CATALOG.get("backgrounds", {}).get(character["background_id"], {}).get("name", character["background_id"]),
    }
