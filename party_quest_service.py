"""Shared, roster-locked party quests with individual reward claims."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import uuid

try:
    from .currency_service import MAX_SQLITE_INTEGER, apply_currency_delta
    from .db import utc_now
    from .game_catalog import EXPLORATION_ALLOWED_LOCATION_IDS, ITEM_CATALOG, PARTY_QUEST_DEFINITIONS, TRAVEL_LOCATIONS
    from .game_errors import GameActionError
except ImportError:
    from currency_service import MAX_SQLITE_INTEGER, apply_currency_delta
    from db import utc_now
    from game_catalog import EXPLORATION_ALLOWED_LOCATION_IDS, ITEM_CATALOG, PARTY_QUEST_DEFINITIONS, TRAVEL_LOCATIONS
    from game_errors import GameActionError


def _fail(code: str, message: str, status: int = 409) -> None:
    raise GameActionError(code, message, status)


def _text(value, limit=128) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def _amount(value, maximum=MAX_SQLITE_INTEGER) -> bool:
    return type(value) is int and 1 <= value <= maximum


def _valid_definition(quest_id, rule) -> bool:
    if not _text(quest_id) or not isinstance(rule, dict) or set(rule) != {
        "version", "title", "description", "task_item_id", "objectives", "reward_copper",
    }:
        return False
    objectives = rule["objectives"]
    return (
        _text(rule["version"]) and _text(rule["title"]) and _text(rule["description"], 1000)
        and _text(rule["task_item_id"]) and isinstance(ITEM_CATALOG, dict)
        and rule["task_item_id"] in ITEM_CATALOG
        and isinstance(ITEM_CATALOG.get(rule["task_item_id"]), dict)
        and _text(ITEM_CATALOG[rule["task_item_id"]].get("name"))
        and ITEM_CATALOG[rule["task_item_id"]].get("type") == "任务物品"
        and _amount(rule["reward_copper"])
        and isinstance(objectives, dict) and bool(objectives)
        and all(
            _text(key) and isinstance(goal, dict) and set(goal) == {"location_id", "required"}
            and _text(goal["location_id"]) and goal["location_id"] in EXPLORATION_ALLOWED_LOCATION_IDS
            and _text(TRAVEL_LOCATIONS.get(goal["location_id"], {}).get("name"))
            and _amount(goal["required"])
            for key, goal in objectives.items()
        )
    )


def _preview(quest_id, rule) -> dict:
    quest = {
        "quest_id": quest_id,
        "definition_version": rule["version"],
        "title": rule["title"],
        "description": rule["description"],
        "task_item_id": rule["task_item_id"],
        "reward_copper": rule["reward_copper"],
        "objectives": [
            {"objective_id": key, "location_id": goal["location_id"],
             "location_name": TRAVEL_LOCATIONS[goal["location_id"]]["name"],
             "required": goal["required"], "progress": 0}
            for key, goal in sorted(rule["objectives"].items())
        ],
    }
    normalized = json.dumps(quest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    quest["quest_version"] = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return quest


def has_active_party_quest(connection: sqlite3.Connection, character_id: str) -> bool:
    return connection.execute("""
        SELECT 1
        FROM party_quest_members AS member
        JOIN party_quest_instances AS quest ON quest.id = member.party_quest_id
        WHERE member.character_id = ? AND member.left_at IS NULL AND quest.status = 'active'
        LIMIT 1
    """, (character_id,)).fetchone() is not None


def startable_party_quests(connection: sqlite3.Connection, party_id: str) -> list[dict]:
    if connection.execute("""
        SELECT 1 FROM party_quest_instances WHERE party_id = ? AND status = 'active'
    """, (party_id,)).fetchone():
        return []
    rows = connection.execute("""
        SELECT character_id FROM party_members WHERE party_id = ? ORDER BY joined_at, character_id
    """, (party_id,)).fetchall()
    if not rows or any(has_active_party_quest(connection, row["character_id"]) for row in rows):
        return []
    captain_id = connection.execute(
        "SELECT captain_character_id FROM parties WHERE id = ? AND status = 'active'", (party_id,),
    ).fetchone()
    if captain_id is None:
        return []
    result = []
    for quest_id, rule in PARTY_QUEST_DEFINITIONS.items():
        if not _valid_definition(quest_id, rule):
            logging.getLogger(__name__).error("Invalid party quest definition: %r", quest_id)
            continue
        if not connection.execute("""
            SELECT 1 FROM inventory_stacks
            WHERE character_id = ? AND container_id = 'inventory' AND item_id = ? AND quantity > 0
        """, (captain_id["captain_character_id"], rule["task_item_id"])).fetchone():
            continue
        preview = _preview(quest_id, rule)
        preview["task_item_name"] = ITEM_CATALOG[rule["task_item_id"]]["name"]
        result.append(preview)
    return result


def start_party_quest(
    connection: sqlite3.Connection, party_id: str, captain_id: str, payload: dict, now: str,
) -> dict:
    quest_id = payload["quest_id"]
    rule = PARTY_QUEST_DEFINITIONS.get(quest_id)
    if rule is None:
        _fail("CONTENT_NOT_FOUND", "组队任务不存在或尚未开放", 404)
    if not _valid_definition(quest_id, rule):
        _fail("INTERNAL_ERROR", "组队任务配置异常，暂时无法开始", 500)
    preview = _preview(quest_id, rule)
    if payload["quest_version"] != preview["quest_version"]:
        _fail("QUEST_CHANGED", "任务条件已变化，请刷新后重新开始", 409)
    if connection.execute("""
        SELECT 1 FROM party_quest_instances WHERE party_id = ? AND status = 'active'
    """, (party_id,)).fetchone():
        _fail("PARTY_QUEST_IN_PROGRESS", "队伍已有进行中的任务")
    member_ids = [row["character_id"] for row in connection.execute(
        "SELECT character_id FROM party_members WHERE party_id = ? ORDER BY joined_at, character_id",
        (party_id,),
    )]
    if not member_ids or captain_id not in member_ids:
        _fail("PARTY_NOT_FOUND", "当前队伍成员已变化，请刷新后重试", 409)
    if any(has_active_party_quest(connection, member_id) for member_id in member_ids):
        _fail("PARTY_QUEST_IN_PROGRESS", "队伍成员已有进行中的组队任务")
    item = connection.execute("""
        SELECT 1 FROM inventory_stacks
        WHERE character_id = ? AND container_id = 'inventory' AND item_id = ? AND quantity > 0
    """, (captain_id, rule["task_item_id"])).fetchone()
    if item is None:
        _fail("INSUFFICIENT_ITEMS", "队长背包中没有所需的组队任务道具", 422)

    quest_instance_id = str(uuid.uuid4())
    connection.execute("""
        INSERT INTO party_quest_instances
        (id, party_id, quest_id, definition_version, title, description, task_item_id,
         reward_copper, status, started_by_character_id, started_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
    """, (quest_instance_id, party_id, quest_id, preview["definition_version"], preview["title"],
          preview["description"], preview["task_item_id"], preview["reward_copper"], captain_id, now))
    connection.executemany("""
        INSERT INTO party_quest_objectives
        (party_quest_id, objective_id, location_id, location_name, required)
        VALUES (?, ?, ?, ?, ?)
    """, [(quest_instance_id, objective["objective_id"], objective["location_id"],
           objective["location_name"], objective["required"]) for objective in preview["objectives"]])
    connection.executemany("""
        INSERT INTO party_quest_members (party_quest_id, character_id, joined_at)
        VALUES (?, ?, ?)
    """, [(quest_instance_id, member_id, now) for member_id in member_ids])
    connection.execute("""
        UPDATE party_requests SET status = 'cancelled', resolved_at = ?
        WHERE party_id = ? AND status = 'pending'
    """, (now, party_id))
    connection.execute("""
        UPDATE parties SET version = version + 1, updated_at = ?
        WHERE id = ? AND status = 'active'
    """, (now, party_id))
    party_version = connection.execute("SELECT version FROM parties WHERE id = ?", (party_id,)).fetchone()[0]
    connection.execute("""
        INSERT INTO party_events
        (party_id, event_type, actor_character_id, target_character_id, detail_json, created_at)
        VALUES (?, 'party.quest_started', ?, NULL, ?, ?)
    """, (party_id, captain_id, json.dumps({"party_quest_id": quest_instance_id, "quest_id": quest_id}), now))
    return {"party_quest_id": quest_instance_id, "quest_id": quest_id,
            "party_version": party_version, "member_count": len(member_ids), "status": "active"}


def record_party_exploration(
    connection: sqlite3.Connection, character_id: str, location_id: str, event_id: str,
) -> list[dict]:
    rows = connection.execute("""
        SELECT quest.id AS party_quest_id, quest.title, objective.objective_id,
               objective.progress, objective.required
        FROM party_quest_members AS member
        JOIN party_quest_instances AS quest ON quest.id = member.party_quest_id
        JOIN party_quest_objectives AS objective ON objective.party_quest_id = quest.id
        WHERE member.character_id = ? AND member.left_at IS NULL AND quest.status = 'active'
          AND objective.location_id = ? AND objective.progress < objective.required
        ORDER BY quest.id, objective.objective_id
    """, (character_id, location_id)).fetchall()
    updates = []
    for row in rows:
        inserted = connection.execute("""
            INSERT INTO party_quest_progress_events (party_quest_id, objective_id, event_id)
            VALUES (?, ?, ?) ON CONFLICT DO NOTHING
        """, (row["party_quest_id"], row["objective_id"], event_id))
        if not inserted.rowcount:
            continue
        connection.execute("""
            UPDATE party_quest_objectives SET progress = progress + 1
            WHERE party_quest_id = ? AND objective_id = ? AND progress < required
        """, (row["party_quest_id"], row["objective_id"]))
        progress = row["progress"] + 1
        completed = False
        if progress == row["required"]:
            completed_at = utc_now()
            changed = connection.execute("""
                UPDATE party_quest_instances SET status = 'complete', completed_at = ?, ended_at = ?
                WHERE id = ? AND status = 'active' AND NOT EXISTS (
                    SELECT 1 FROM party_quest_objectives
                    WHERE party_quest_id = ? AND progress < required
                )
            """, (completed_at, completed_at, row["party_quest_id"], row["party_quest_id"]))
            completed = bool(changed.rowcount)
        updates.append({"party_quest_id": row["party_quest_id"], "objective_id": row["objective_id"],
                        "title": row["title"], "progress": progress, "required": row["required"],
                        "completed": completed})
    changed_quests = {}
    for update in updates:
        changed_quests.setdefault(update["party_quest_id"], []).append(update)
    for party_quest_id, quest_updates in changed_quests.items():
        party = connection.execute(
            "SELECT party_id FROM party_quest_instances WHERE id = ?", (party_quest_id,),
        ).fetchone()
        now = utc_now()
        connection.execute("""
            UPDATE parties SET version = version + 1, updated_at = ?
            WHERE id = ? AND status = 'active'
        """, (now, party["party_id"]))
        connection.execute("""
            INSERT INTO party_events
            (party_id, event_type, actor_character_id, target_character_id, detail_json, created_at)
            VALUES (?, 'party.quest_progressed', ?, NULL, ?, ?)
        """, (party["party_id"], character_id,
              json.dumps({"party_quest_id": party_quest_id,
                          "objectives": [{"objective_id": update["objective_id"],
                                          "progress": update["progress"],
                                          "completed": update["completed"]}
                                         for update in quest_updates]}, sort_keys=True), now))
    return updates


def claim_party_quest(
    connection: sqlite3.Connection, character_id: str, party_quest_id: str, event_id: str, now: str,
) -> dict:
    member = connection.execute("""
        SELECT member.left_at, member.claim_event_id, quest.quest_id, quest.title, quest.reward_copper,
               quest.status, member.reward_eligible
        FROM party_quest_members AS member
        JOIN party_quest_instances AS quest ON quest.id = member.party_quest_id
        WHERE member.party_quest_id = ? AND member.character_id = ?
    """, (party_quest_id, character_id)).fetchone()
    if member is None:
        _fail("PARTY_PERMISSION_DENIED", "当前角色不属于这项组队任务", 403)
    if not member["reward_eligible"]:
        _fail("ACTION_NOT_ALLOWED", "离队角色不能领取组队任务奖励")
    if member["status"] != "complete":
        _fail("ACTION_NOT_ALLOWED", "组队任务尚未完成或已取消")
    if member["claim_event_id"] is not None:
        _fail("ACTION_NOT_ALLOWED", "该角色已经领取过任务奖励")
    changed = connection.execute("""
        UPDATE party_quest_members SET claimed_at = ?, claim_event_id = ?
        WHERE party_quest_id = ? AND character_id = ? AND reward_eligible = 1 AND claim_event_id IS NULL
    """, (now, event_id, party_quest_id, character_id))
    if not changed.rowcount:
        _fail("ACTION_NOT_ALLOWED", "该角色已经领取过任务奖励")
    reward = member["reward_copper"]
    balance = apply_currency_delta(connection, character_id, reward, "party_quest.claim", event_id)
    result = {"party_quest_id": party_quest_id, "quest_id": member["quest_id"], "status": "claimed",
              "reward_copper": reward, "balance_after": balance,
              "message": f"已领取「{member['title']}」的个人奖励，获得 {reward} 铜币。"}
    if reward > 2**53 - 1:
        result["reward_copper_text"] = str(reward)
    if balance > 2**53 - 1:
        result["balance_after_text"] = str(balance)
    return result


def cancel_party_quest(
    connection: sqlite3.Connection, party_id: str, requested_quest_id: str, now: str,
) -> str:
    row = connection.execute("""
        SELECT id FROM party_quest_instances
        WHERE party_id = ? AND id = ? AND status = 'active'
    """, (party_id, requested_quest_id)).fetchone()
    if row is None:
        _fail("PARTY_QUEST_NOT_FOUND", "没有进行中的组队任务", 404)
    connection.execute("""
        UPDATE party_quest_instances SET status = 'cancelled', ended_at = ?
        WHERE id = ? AND status = 'active'
    """, (now, row["id"]))
    return row["id"]


def fail_party_quest(connection: sqlite3.Connection, party_quest_id: str, now: str | None = None) -> bool:
    """Mark a task failed from a trusted server-side rule and leave all rewards unclaimable."""
    timestamp = now or utc_now()
    changed = connection.execute("""
        UPDATE party_quest_instances SET status = 'failed', ended_at = ?
        WHERE id = ? AND status = 'active'
    """, (timestamp, party_quest_id))
    if changed.rowcount:
        party_id = connection.execute(
            "SELECT party_id FROM party_quest_instances WHERE id = ?", (party_quest_id,),
        ).fetchone()["party_id"]
        connection.execute("""
            UPDATE parties SET version = version + 1, updated_at = ?
            WHERE id = ? AND status = 'active'
        """, (timestamp, party_id))
        connection.execute("""
            INSERT INTO party_events
            (party_id, event_type, actor_character_id, target_character_id, detail_json, created_at)
            VALUES (?, 'party.quest_failed', NULL, NULL, ?, ?)
        """, (party_id, json.dumps({"party_quest_id": party_quest_id}), timestamp))
    return bool(changed.rowcount)


def mark_party_quest_member_left(connection: sqlite3.Connection, character_id: str, now: str) -> int:
    changed = connection.execute("""
        UPDATE party_quest_members
        SET left_at = ?,
            reward_eligible = CASE
                WHEN party_quest_id IN (
                    SELECT id FROM party_quest_instances WHERE status = 'active'
                ) THEN 0 ELSE reward_eligible
            END
        WHERE character_id = ? AND left_at IS NULL
          AND party_quest_id IN (
              SELECT id FROM party_quest_instances WHERE status IN ('active', 'complete')
          )
    """, (now, character_id))
    active = connection.execute("""
        SELECT quest.id, quest.party_id FROM party_quest_instances AS quest
        WHERE quest.status = 'active' AND EXISTS (
            SELECT 1 FROM party_quest_members AS departed
            WHERE departed.party_quest_id = quest.id AND departed.character_id = ?
              AND departed.left_at = ?
        ) AND NOT EXISTS (
            SELECT 1 FROM party_quest_members AS member
            WHERE member.party_quest_id = quest.id AND member.left_at IS NULL
        )
    """, (character_id, now)).fetchall()
    for quest in active:
        connection.execute("""
            UPDATE party_quest_instances SET status = 'cancelled', ended_at = ?
            WHERE id = ? AND status = 'active'
        """, (now, quest["id"]))
        connection.execute("""
            INSERT INTO party_events
            (party_id, event_type, actor_character_id, target_character_id, detail_json, created_at)
            VALUES (?, 'party.quest_cancelled', ?, NULL, ?, ?)
        """, (quest["party_id"], character_id,
              json.dumps({"party_quest_id": quest["id"], "reason": "no_active_members"}), now))
    return changed.rowcount


def party_quest_view(connection: sqlite3.Connection, character_id: str) -> list[dict]:
    quests = connection.execute("""
        SELECT quest.*, member.claim_event_id, member.reward_eligible, party.version AS party_version,
               party.status AS party_status
        FROM party_quest_members AS member
        JOIN party_quest_instances AS quest ON quest.id = member.party_quest_id
        JOIN parties AS party ON party.id = quest.party_id
        WHERE member.character_id = ? AND (
            (quest.status = 'active' AND member.left_at IS NULL)
            OR (quest.status = 'complete' AND member.claim_event_id IS NULL AND member.reward_eligible = 1)
        )
        ORDER BY quest.started_at DESC, quest.id DESC
    """, (character_id,)).fetchall()
    result = []
    for quest in quests:
        objectives = connection.execute("""
            SELECT objective_id, location_id, location_name, required, progress
            FROM party_quest_objectives WHERE party_quest_id = ? ORDER BY objective_id
        """, (quest["id"],)).fetchall()
        members = connection.execute("""
            SELECT member.character_id, character.name, member.left_at,
                   member.claim_event_id, member.claimed_at, member.reward_eligible
            FROM party_quest_members AS member
            JOIN characters AS character ON character.id = member.character_id
            WHERE member.party_quest_id = ?
            ORDER BY member.joined_at, member.character_id
        """, (quest["id"],)).fetchall()
        item = {
            "id": quest["id"], "party_id": quest["party_id"],
            "party_version": quest["party_version"], "party_status": quest["party_status"],
            "quest_id": quest["quest_id"], "title": quest["title"],
            "description": quest["description"], "task_item_id": quest["task_item_id"],
            "reward_copper": quest["reward_copper"], "status": quest["status"],
            "objectives": [{key: row[key] for key in
                            ("objective_id", "location_id", "location_name", "required", "progress")}
                           for row in objectives],
            "members": [{"character_id": row["character_id"], "name": row["name"],
                         "left": row["left_at"] is not None,
                         "reward_eligible": bool(row["reward_eligible"]),
                         "claimed": row["claim_event_id"] is not None}
                        for row in members],
            "can_claim": quest["status"] == "complete" and quest["claim_event_id"] is None
                         and bool(quest["reward_eligible"]),
        }
        if quest["reward_copper"] > 2**53 - 1:
            item["reward_copper_text"] = str(quest["reward_copper"])
        result.append(item)
    return result
