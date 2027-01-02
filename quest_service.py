"""One-time exploration quests, settled inside the caller's game action transaction."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3

try:
    from .currency_service import MAX_SQLITE_INTEGER, apply_currency_delta
    from .db import utc_now
    from .game_catalog import EXPLORATION_ALLOWED_LOCATION_IDS, QUEST_DEFINITIONS, TRAVEL_LOCATIONS
    from .game_errors import GameActionError, validate_intent
    from .game_state import MAX_JS_SAFE_INTEGER
except ImportError:
    from currency_service import MAX_SQLITE_INTEGER, apply_currency_delta
    from db import utc_now
    from game_catalog import EXPLORATION_ALLOWED_LOCATION_IDS, QUEST_DEFINITIONS, TRAVEL_LOCATIONS
    from game_errors import GameActionError, validate_intent
    from game_state import MAX_JS_SAFE_INTEGER


def _text(value, limit=128):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def _amount(value, maximum=MAX_JS_SAFE_INTEGER):
    return type(value) is int and 1 <= value <= maximum


def _valid_definition(quest_id, rule):
    if not _text(quest_id) or not isinstance(rule, dict) or set(rule) != {
        "version", "title", "description", "location_id", "minimum_level", "objectives", "reward_copper",
    }:
        return False
    objectives = rule["objectives"]
    return (
        _text(rule["version"]) and _text(rule["title"]) and _text(rule["description"], 1000)
        and _text(rule["location_id"]) and rule["location_id"] in TRAVEL_LOCATIONS
        and _amount(rule["minimum_level"]) and _amount(rule["reward_copper"], MAX_SQLITE_INTEGER)
        and isinstance(objectives, dict) and bool(objectives)
        and all(
            _text(key) and isinstance(goal, dict) and set(goal) == {"location_id", "required"}
            and _text(goal["location_id"]) and goal["location_id"] in EXPLORATION_ALLOWED_LOCATION_IDS
            and _text(TRAVEL_LOCATIONS.get(goal["location_id"], {}).get("name"))
            and _amount(goal["required"])
            for key, goal in objectives.items()
        )
    )


def _reward(amount):
    result = {"reward_copper": amount}
    if amount > MAX_JS_SAFE_INTEGER:
        result["reward_copper_text"] = str(amount)
    return result


def _preview(quest_id, rule):
    """Fingerprint the terms as displayed, even if an editor forgets to bump the version."""
    quest = {
        "quest_id": quest_id, "definition_version": rule["version"], "status": "available",
        "title": rule["title"], "description": rule["description"], **_reward(rule["reward_copper"]),
        "location_id": rule["location_id"], "minimum_level": rule["minimum_level"],
        "objectives": [
            {"objective_id": key, "location_id": goal["location_id"],
             "location_name": TRAVEL_LOCATIONS[goal["location_id"]]["name"],
             "required": goal["required"], "progress": 0}
            for key, goal in sorted(rule["objectives"].items())
        ],
    }
    quest["quest_version"] = hashlib.sha256(json.dumps(quest, sort_keys=True).encode()).hexdigest()
    return quest


def _eligible(rule, level, location_id):
    return rule["location_id"] == location_id and level >= rule["minimum_level"]


def quest_list(connection: sqlite3.Connection, character, location_id: str) -> list[dict]:
    """Read accepted terms from the database, and only new offers from the catalog."""
    quests = {}
    rows = connection.execute("""
        SELECT q.quest_id, q.definition_version, q.title, q.description, q.status, q.reward_copper,
               o.objective_id, o.location_id, o.location_name, o.required, o.progress
        FROM quest_instances q JOIN quest_objectives o USING (character_id, quest_id)
        WHERE q.character_id = ?
        ORDER BY q.accepted_at, q.quest_id, o.objective_id
    """, (character["id"],))
    for row in rows:
        quest_id = row["quest_id"]
        if quest_id not in quests:
            quests[quest_id] = {
                "quest_id": quest_id, "definition_version": row["definition_version"],
                "title": row["title"], "description": row["description"], "status": row["status"],
                "objectives": [], **_reward(row["reward_copper"]),
            }
        quests[quest_id]["objectives"].append({
            key: row[key] for key in ("objective_id", "location_id", "location_name", "required", "progress")
        })
    for quest_id, rule in QUEST_DEFINITIONS.items():
        if quest_id in quests:
            continue
        if not _valid_definition(quest_id, rule):
            logging.getLogger(__name__).error("Invalid quest definition: %r", quest_id)
            continue
        if _eligible(rule, character["level"], location_id):
            quests[quest_id] = _preview(quest_id, rule)
    return list(quests.values())


def quest_service_status(character, quests):
    accepted = {q["quest_id"] for q in quests}
    rules = [rule for key, rule in QUEST_DEFINITIONS.items()
             if key not in accepted and _valid_definition(key, rule)]
    places = sorted({rule["location_id"] for rule in rules})
    if any(q["status"] != "claimed" for q in quests):
        return {"status": "open", "locations": places}
    if rules:
        eligible = [r for r in rules if r["minimum_level"] <= character["level"]]
        if not eligible:
            return {"status": "locked", "locations": places,
                    "minimum_level": min(r["minimum_level"] for r in rules)}
        return {"status": "elsewhere", "locations": sorted({r["location_id"] for r in eligible})}
    return {"status": "completed" if quests else "error" if QUEST_DEFINITIONS else "closed", "locations": []}


def _accept(connection, character, state, payload, now):
    validate_intent(payload, "quest_id", "quest_version")
    quest_id = payload["quest_id"]
    cid = character["id"]
    if connection.execute("SELECT 1 FROM quest_instances WHERE character_id = ? AND quest_id = ?",
                          (cid, quest_id)).fetchone():
        raise GameActionError("ACTION_NOT_ALLOWED", "该任务已接取，不能重复接取。", 409)
    if quest_id not in QUEST_DEFINITIONS:
        raise GameActionError("CONTENT_NOT_FOUND", "任务不存在或已下架。", 404)
    rule = QUEST_DEFINITIONS[quest_id]
    if not _valid_definition(quest_id, rule):
        raise GameActionError("INTERNAL_ERROR", "任务配置异常，暂时无法接取。", 500)
    quest = _preview(quest_id, rule)
    if payload["quest_version"] != quest["quest_version"]:
        raise GameActionError("QUEST_CHANGED", "任务条件已变化，请重新确认。", 409)
    if not _eligible(rule, character["level"], state["current_location_id"]):
        raise GameActionError("ACTION_NOT_ALLOWED", "当前地点或等级不满足接取条件。", 409)
    connection.execute("""
        INSERT INTO quest_instances
        (character_id, quest_id, definition_version, title, description, reward_copper, status, accepted_at)
        VALUES (?, ?, ?, ?, ?, ?, 'active', ?)
    """, (cid, quest_id, quest["definition_version"], quest["title"], quest["description"],
          quest["reward_copper"], now))
    connection.executemany("""
        INSERT INTO quest_objectives
        (character_id, quest_id, objective_id, location_id, location_name, required)
        VALUES (?, ?, ?, ?, ?, ?)
    """, [(cid, quest_id, goal["objective_id"], goal["location_id"], goal["location_name"], goal["required"])
          for goal in quest["objectives"]])
    return {"quest_id": quest_id, "definition_version": quest["definition_version"], "status": "active",
            "message": f"已接取任务「{quest['title']}」。"}


def record_exploration(connection, character_id, location_id, event_id):
    """Only an exploration settlement can emit progress. A retry must not count twice."""
    rows = connection.execute("""
        SELECT o.quest_id, o.objective_id, o.progress, o.required, q.title
        FROM quest_objectives o JOIN quest_instances q USING (character_id, quest_id)
        WHERE o.character_id = ? AND o.location_id = ? AND o.progress < o.required AND q.status = 'active'
        ORDER BY o.quest_id, o.objective_id
    """, (character_id, location_id)).fetchall()
    updates = []
    for row in rows:
        key = (character_id, row["quest_id"], row["objective_id"])
        event = connection.execute("""
            INSERT INTO quest_progress_events (character_id, quest_id, objective_id, event_id)
            VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING
        """, (*key, event_id))
        if not event.rowcount:
            continue
        connection.execute("""
            UPDATE quest_objectives SET progress = progress + 1
            WHERE character_id = ? AND quest_id = ? AND objective_id = ?
        """, key)
        progress = row["progress"] + 1
        complete = False
        if progress == row["required"]:
            changed = connection.execute("""
                UPDATE quest_instances SET status = 'complete', completed_at = ?
                WHERE character_id = ? AND quest_id = ? AND status = 'active'
                  AND NOT EXISTS (
                      SELECT 1 FROM quest_objectives
                      WHERE character_id = ? AND quest_id = ? AND progress < required
                  )
            """, (utc_now(), character_id, row["quest_id"], character_id, row["quest_id"]))
            complete = bool(changed.rowcount)
        updates.append({"quest_id": row["quest_id"], "objective_id": row["objective_id"],
                        "title": row["title"], "progress": progress, "required": row["required"],
                        "completed": complete})
    return updates


def _claim(connection, cid, payload, event_id, now):
    validate_intent(payload, "quest_id")
    quest_id = payload["quest_id"]
    changed = connection.execute("""
        UPDATE quest_instances SET status = 'claimed', claimed_at = ?, claim_event_id = ?
        WHERE character_id = ? AND quest_id = ? AND status = 'complete'
    """, (now, event_id, cid, quest_id))
    if not changed.rowcount:
        raise GameActionError("ACTION_NOT_ALLOWED", "任务尚未完成或奖励已领取。", 409)
    quest = connection.execute("""
        SELECT title, definition_version, reward_copper FROM quest_instances WHERE claim_event_id = ?
    """, (event_id,)).fetchone()
    reward = quest["reward_copper"]
    balance = apply_currency_delta(connection, cid, reward, "quest.claim", event_id)
    result = {"quest_id": quest_id, "definition_version": quest["definition_version"], "status": "claimed",
              **_reward(reward), "balance_after": balance,
              "message": f"已领取「{quest['title']}」的奖励，获得 {reward} 铜币。"}
    if balance > MAX_JS_SAFE_INTEGER:
        result["balance_after_text"] = str(balance)
    return result


def execute_quest(connection, character, state, action, payload, event_id):
    now = utc_now()
    if action == "quest.accept":
        result = _accept(connection, character, state, payload, now)
    elif action == "quest.claim":
        result = _claim(connection, character["id"], payload, event_id, now)
    else:
        raise GameActionError("ACTION_NOT_ALLOWED", "不支持该任务动作。", 409)
    connection.execute("""
        UPDATE game_states SET state_version = state_version + 1, updated_at = ? WHERE character_id = ?
    """, (now, character["id"]))
    return result
