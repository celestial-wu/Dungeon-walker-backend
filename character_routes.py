"""API endpoints for character creation, retrieval, and deletion."""

from __future__ import annotations

import json
import uuid
from contextlib import closing

from flask import Blueprint, current_app, jsonify, request, session

try:
    from .auth import current_user, login_required
    from .character_rules import preview_character, validate_and_build
    from .config import MAX_CHARACTERS_PER_USER
    from .db import connect_db, serialize_request, utc_now
    from .http_utils import error_response
    from .serializers import serialize_character
except ImportError:
    from auth import current_user, login_required
    from character_rules import preview_character, validate_and_build
    from config import MAX_CHARACTERS_PER_USER
    from db import connect_db, serialize_request, utc_now
    from http_utils import error_response
    from serializers import serialize_character


character_api_bp = Blueprint("character_api", __name__)


@character_api_bp.get("/health")
def health():
    return jsonify({"status": "ok", "rule_set": "2024"})


@character_api_bp.get("/api/v1/game/<character_id>/state")
@login_required
def get_game_state(character_id: str):
    with closing(connect_db(current_app)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        character = connection.execute(
            "SELECT * FROM characters WHERE id = ? AND owner_id = ?",
            (character_id, session["user_id"]),
        ).fetchone()
        if not character:
            return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
        connection.execute(
            """INSERT OR IGNORE INTO game_states
               (character_id, hp_current, created_at, updated_at) VALUES (?, ?, ?, ?)""",
            (character_id, json.loads(character["derived_stats_json"])["hit_points"]["current"], utc_now(), utc_now()),
        )
        state = connection.execute("SELECT * FROM game_states WHERE character_id = ?", (character_id,)).fetchone()
        connection.commit()
    derived = json.loads(character["derived_stats_json"])
    return jsonify({
        "state": {
            "version": state["state_version"],
            "character": {"id": character["id"], "name": character["name"], "level": character["level"], "experience_points": character["experience_points"]},
            "hp": {"current": state["hp_current"], "maximum": derived["hit_points"]["maximum"], "temporary": state["hp_temporary"]},
            "injuries": state["injuries"],
            "location": {"id": state["current_location_id"], "name": "冒险者营地"},
            "time_of_day": state["time_of_day"],
        },
        "logs": [], "next_log_cursor": 0,
    })


@character_api_bp.post("/api/v1/characters/preview")
def preview():
    derived, errors = preview_character(request.get_json(silent=True))
    if errors:
        return jsonify({"error": {"code": "INVALID_PREVIEW", "message": "无法预览", "fields": errors}}), 422
    return jsonify({"derived": derived})


@character_api_bp.post("/api/v1/characters")
def create_character():
    if not request.is_json:
        return error_response("INVALID_CONTENT_TYPE", "请求必须使用 application/json", 415)
    payload = request.get_json(silent=True)
    character, errors = validate_and_build(payload)
    if errors:
        return jsonify({"error": {"code": "VALIDATION_FAILED", "message": "角色数据校验失败", "fields": errors}}), 422
    idempotency_key = request.headers.get("Idempotency-Key") or payload.get("idempotency_key")
    if idempotency_key is not None and (not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 128):
        return error_response("INVALID_IDEMPOTENCY_KEY", "幂等键必须是 1 到 128 字符的字符串", 422)
    authenticated_user = current_user()
    if authenticated_user:
        owner_id = authenticated_user["id"]
        character["owner_id"] = owner_id
    else:
        owner_id = character["owner_id"]
    request_payload_json = serialize_request(payload)
    with closing(connect_db(current_app)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        if idempotency_key:
            existing = connection.execute("SELECT * FROM characters WHERE owner_id = ? AND idempotency_key = ?", (owner_id, idempotency_key)).fetchone()
            if existing:
                existing_payload = existing["request_payload_json"] if "request_payload_json" in existing.keys() else None
                if existing_payload and existing_payload != request_payload_json:
                    return error_response("IDEMPOTENCY_KEY_REUSED", "同一幂等键不能用于不同角色数据", 409)
                return jsonify({"character": serialize_character(existing), "idempotent_replay": True}), 200
        count = connection.execute("SELECT COUNT(*) FROM characters WHERE owner_id = ?", (owner_id,)).fetchone()[0]
        if count >= MAX_CHARACTERS_PER_USER:
            return error_response("CHARACTER_LIMIT_REACHED", f"每个用户最多创建 {MAX_CHARACTERS_PER_USER} 个角色", 409)
        character_id = str(uuid.uuid4())
        created_at = utc_now()
        connection.execute(
            """
            INSERT INTO characters (id, owner_id, name, rule_set, level, species_id, lineage_id, class_id, subclass_id, background_id,
                base_ability_scores_json, final_ability_scores_json, choices_json, derived_stats_json, rules_snapshot_json, created_at, idempotency_key, request_payload_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (character_id, owner_id, character["name"], character["rule_set"], character["level"], character["species_id"], character["lineage_id"], character["class_id"], character["subclass_id"], character["background_id"],
             json.dumps({"generation": character["base_ability_scores"], "boosts": character["background_boosts"]}, ensure_ascii=False), json.dumps(character["final_ability_scores"], ensure_ascii=False),
             json.dumps({**character["choices"], "details": character["details"]}, ensure_ascii=False), json.dumps(character["derived"], ensure_ascii=False), json.dumps(character["rules_snapshot"], ensure_ascii=False), created_at, idempotency_key, request_payload_json),
        )
        row = connection.execute("SELECT * FROM characters WHERE id = ?", (character_id,)).fetchone()
        connection.commit()
    return jsonify({"character": serialize_character(row)}), 201


@character_api_bp.get("/api/v1/characters/<character_id>")
def get_character(character_id: str):
    with closing(connect_db(current_app)) as connection:
        user = current_user()
        if user:
            row = connection.execute("SELECT * FROM characters WHERE id = ? AND owner_id = ?", (character_id, user["id"])).fetchone()
        else:
            row = connection.execute("SELECT * FROM characters WHERE id = ?", (character_id,)).fetchone()
    if not row:
        return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
    return jsonify({"character": serialize_character(row)})


@character_api_bp.delete("/api/v1/characters/<character_id>")
@login_required
def delete_character(character_id: str):
    with closing(connect_db(current_app)) as connection:
        deleted = connection.execute(
            "DELETE FROM characters WHERE id = ? AND owner_id = ?",
            (character_id, session["user_id"]),
        )
        if not deleted.rowcount:
            return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
        connection.commit()
    return "", 204
