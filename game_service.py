"""Transactional game action execution."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import uuid

try:
    from .db import utc_now
    from .game_catalog import (
        REST_ALLOWED_LOCATION_IDS,
        REST_RULES,
        TIME_OF_DAY_NEXT,
        TRAVEL_LOCATIONS,
        TRAVEL_ROUTES,
        TRAVEL_RULES,
    )
    from .game_state import ensure_game_state, load_owned_character, state_with_hp_maximum
except ImportError:
    from db import utc_now
    from game_catalog import REST_ALLOWED_LOCATION_IDS, REST_RULES, TIME_OF_DAY_NEXT, TRAVEL_LOCATIONS, TRAVEL_ROUTES, TRAVEL_RULES
    from game_state import ensure_game_state, load_owned_character, state_with_hp_maximum


class GameActionError(Exception):
    def __init__(self, code: str, message: str, status: int, fields=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.fields = fields or []


def request_hash(payload: dict) -> str:
    normalized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _validate_action_payload(payload: dict) -> tuple[str, int, dict]:
    if not isinstance(payload, dict):
        raise GameActionError("INVALID_JSON", "请求体必须是 JSON 对象", 400)
    action = payload.get("action")
    expected_version = payload.get("expected_state_version")
    action_payload = payload.get("payload", {})
    fields = []
    if not isinstance(action, str) or not action.strip():
        fields.append({"field": "action", "message": "必须是非空字符串"})
    if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 1:
        fields.append({"field": "expected_state_version", "message": "必须是正整数"})
    if not isinstance(action_payload, dict):
        fields.append({"field": "payload", "message": "必须是 JSON 对象"})
    if fields:
        raise GameActionError("VALIDATION_FAILED", "动作请求格式错误", 422, fields)
    return action.strip(), expected_version, action_payload


def _execute_tactic_set(connection: sqlite3.Connection, state: sqlite3.Row, payload: dict) -> dict:
    tactic_id = payload.get("tactic_id")
    valid_tactics = {"careful", "balanced", "aggressive"}
    if tactic_id not in valid_tactics:
        raise GameActionError(
            "VALIDATION_FAILED",
            "无效的战术倾向",
            422,
            [{"field": "payload.tactic_id", "message": "必须是 careful、balanced 或 aggressive"}],
        )
    now = utc_now()
    connection.execute(
        """
        UPDATE game_states
        SET tactic_id = ?, state_version = state_version + 1, updated_at = ?
        WHERE character_id = ?
        """,
        (tactic_id, now, state["character_id"]),
    )
    return {"tactic_id": tactic_id}


def _execute_rest(connection: sqlite3.Connection, state: dict, payload: dict) -> dict:
    kind = payload.get("kind")
    if kind not in REST_RULES:
        raise GameActionError(
            "VALIDATION_FAILED",
            "无效的休息类型",
            422,
            [{"field": "payload.kind", "message": "必须是 short 或 long"}],
        )
    requested_location = payload.get("location_id", state["current_location_id"])
    if not isinstance(requested_location, str) or requested_location != state["current_location_id"]:
        raise GameActionError("ACTION_NOT_ALLOWED", "只能在当前地点休息", 409)
    if requested_location not in REST_ALLOWED_LOCATION_IDS:
        raise GameActionError("ACTION_NOT_ALLOWED", "当前地点不允许休息", 409)

    rules = REST_RULES[kind]
    maximum = state["hp_maximum"]
    current_hp = state["hp_current"]
    current_injuries = state["injuries"]
    restored_hp = max(rules["heal_minimum"], math.ceil(maximum * rules["heal_fraction"]))
    next_hp = min(maximum, current_hp + restored_hp)
    next_injuries = max(0, current_injuries - rules["reduce_injuries"])
    next_time = state["time_of_day"]
    if rules["advance_time"]:
        next_time = TIME_OF_DAY_NEXT.get(next_time, "day")
    if next_hp == current_hp and next_injuries == current_injuries and next_time == state["time_of_day"]:
        raise GameActionError("ACTION_NOT_ALLOWED", "当前状态无需休息", 409)

    connection.execute(
        """
        UPDATE game_states
        SET hp_current = ?, injuries = ?, time_of_day = ?,
            state_version = state_version + 1, updated_at = ?
        WHERE character_id = ?
        """,
        (next_hp, next_injuries, next_time, utc_now(), state["character_id"]),
    )
    return {
        "kind": kind,
        "hp_before": current_hp,
        "hp_after": next_hp,
        "hp_restored": next_hp - current_hp,
        "injuries_before": current_injuries,
        "injuries_after": next_injuries,
        "time_of_day": next_time,
    }


def _execute_travel(connection: sqlite3.Connection, character, state: dict, payload: dict) -> dict:
    destination_id = payload.get("destination_id")
    if not isinstance(destination_id, str) or not destination_id:
        raise GameActionError(
            "VALIDATION_FAILED",
            "必须提供目的地",
            422,
            [{"field": "payload.destination_id", "message": "必须是非空字符串"}],
        )
    destination = TRAVEL_LOCATIONS.get(destination_id)
    if destination is None:
        raise GameActionError("CONTENT_NOT_FOUND", "目的地不存在", 404)
    if destination_id == state["current_location_id"]:
        raise GameActionError("ACTION_NOT_ALLOWED", "已经在该地点", 409)
    if destination_id not in TRAVEL_ROUTES.get(state["current_location_id"], set()):
        raise GameActionError("ACTION_NOT_ALLOWED", "当前地点没有通往该目的地的路线", 409)
    if character["level"] < destination["minimum_level"]:
        raise GameActionError("ACTION_NOT_ALLOWED", "角色等级不足，无法前往该地点", 409)

    next_time = state["time_of_day"]
    if TRAVEL_RULES["advance_time"]:
        next_time = TIME_OF_DAY_NEXT.get(next_time, "day")
    connection.execute(
        """
        UPDATE game_states
        SET current_location_id = ?, time_of_day = ?, state_version = state_version + 1, updated_at = ?
        WHERE character_id = ?
        """,
        (destination_id, next_time, utc_now(), state["character_id"]),
    )
    return {
        "from_location_id": state["current_location_id"],
        "destination_id": destination_id,
        "destination_name": destination["name"],
        "travel_minutes": destination["travel_minutes"],
        "cost_copper": TRAVEL_RULES["cost_copper"],
        "time_of_day": next_time,
    }


def _write_action_log(connection: sqlite3.Connection, character_id: str, state: sqlite3.Row, action: str, result: dict) -> sqlite3.Row:
    event_id = str(uuid.uuid4())
    messages = {
        "tactic.set": "战术倾向已调整。",
        "rest.start": "你完成了休息，状态已经恢复。",
    }
    if action == "travel.move":
        messages[action] = f"你抵达了{result['destination_name']}。"
    connection.execute(
        """
        INSERT INTO game_logs
        (character_id, event_id, event_type, message, detail_json, location_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            character_id,
            event_id,
            "system",
            messages[action],
            json.dumps({"action": action, **result}, ensure_ascii=False),
            state["current_location_id"],
            utc_now(),
        ),
    )
    return connection.execute("SELECT * FROM game_logs WHERE event_id = ?", (event_id,)).fetchone()


def execute_action(
    connection: sqlite3.Connection,
    character_id: str,
    owner_id: str,
    payload: dict,
    idempotency_key: str,
) -> dict:
    action, expected_version, action_payload = _validate_action_payload(payload)
    body_hash = request_hash(payload)
    connection.execute("BEGIN IMMEDIATE")
    try:
        character = load_owned_character(connection, character_id, owner_id)
        if not character:
            raise GameActionError("CHARACTER_NOT_FOUND", "角色不存在", 404)
        existing = connection.execute(
            """
            SELECT request_hash, response_json
            FROM game_action_requests
            WHERE character_id = ? AND idempotency_key = ?
            """,
            (character_id, idempotency_key),
        ).fetchone()
        if existing:
            if existing["request_hash"] != body_hash:
                raise GameActionError("IDEMPOTENCY_KEY_REUSED", "同一幂等键不能用于不同动作", 409)
            return json.loads(existing["response_json"])

        state = state_with_hp_maximum(character, ensure_game_state(connection, character))
        if expected_version != state["state_version"]:
            raise GameActionError("STATE_VERSION_CONFLICT", "角色状态已变化，请重新读取状态", 409)
        if action == "tactic.set":
            result = _execute_tactic_set(connection, state, action_payload)
        elif action == "rest.start":
            result = _execute_rest(connection, state, action_payload)
        elif action == "travel.move":
            result = _execute_travel(connection, character, state, action_payload)
        else:
            raise GameActionError("ACTION_NOT_ALLOWED", "当前动作尚未开放", 409)
        updated_state = connection.execute(
            "SELECT * FROM game_states WHERE character_id = ?",
            (character_id,),
        ).fetchone()
        log = _write_action_log(connection, character_id, updated_state, action, result)
        response = {
            "ok": True,
            "result": result,
            "state_version": updated_state["state_version"],
            "logs": [{
                "id": log["id"],
                "event_id": log["event_id"],
                "event_type": log["event_type"],
                "message": log["message"],
                "detail": json.loads(log["detail_json"]),
                "location_id": log["location_id"],
                "created_at": log["created_at"],
            }],
        }
        connection.execute(
            """
            INSERT INTO game_action_requests
            (character_id, idempotency_key, request_hash, response_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (character_id, idempotency_key, body_hash, json.dumps(response, ensure_ascii=False), utc_now()),
        )
        connection.commit()
        return response
    except Exception:
        connection.rollback()
        raise
