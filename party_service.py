"""Transactional party lifecycle and member-request handling."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid

try:
    from .db import utc_now
    from .game_errors import GameActionError
    from .game_state import load_owned_character
    from .party_quest_service import (
        cancel_party_quest, has_active_party_quest,
        mark_party_quest_member_left, party_quest_view, start_party_quest,
        startable_party_quests,
    )
except ImportError:
    from db import utc_now
    from game_errors import GameActionError
    from game_state import load_owned_character
    from party_quest_service import (
        cancel_party_quest, has_active_party_quest,
        mark_party_quest_member_left, party_quest_view, start_party_quest,
        startable_party_quests,
    )


MAX_PARTY_MEMBERS = 4
PARTY_ACTIONS = {
    "party.create", "party.invite", "party.apply",
    "party.request.accept", "party.request.reject", "party.leave",
    "party.quest.start", "party.quest.cancel",
}


def _fail(code: str, message: str, status: int = 409) -> None:
    raise GameActionError(code, message, status)


def _body_hash(body: dict) -> str:
    encoded = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _validate_body(body: object) -> tuple[str, int, dict]:
    if not isinstance(body, dict):
        raise GameActionError("INVALID_JSON", "组队请求必须是 JSON 对象", 400)
    fields = []
    unknown = sorted(set(body) - {"action", "expected_party_version", "payload"})
    fields.extend({"field": key, "message": "字段不允许由客户端提交"} for key in unknown)
    action = body.get("action")
    if not isinstance(action, str) or action not in PARTY_ACTIONS:
        fields.append({"field": "action", "message": "组队动作无效"})
    version = body.get("expected_party_version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        fields.append({"field": "expected_party_version", "message": "必须是非负整数"})
    payload = body.get("payload", {})
    if not isinstance(payload, dict):
        fields.append({"field": "payload", "message": "必须是 JSON 对象"})
    if fields:
        raise GameActionError("VALIDATION_FAILED", "组队请求格式错误", 422, fields)
    return action, version, payload


def _validate_payload(action: str, payload: dict) -> None:
    allowed = {
        "party.create": set(),
        "party.invite": {"target_character_id"},
        "party.apply": {"party_id"},
        "party.request.accept": {"request_id"},
        "party.request.reject": {"request_id"},
        "party.leave": set(),
        "party.quest.start": {"quest_id", "quest_version"},
        "party.quest.cancel": {"party_quest_id"},
    }[action]
    unknown = sorted(set(payload) - allowed)
    missing = sorted(allowed - set(payload))
    fields = [{"field": f"payload.{key}", "message": "字段不允许由客户端提交"} for key in unknown]
    fields.extend({"field": f"payload.{key}", "message": "必须提供此字段"} for key in missing)
    for key in allowed.intersection(payload):
        value = payload[key]
        maximum = 256 if key == "quest_version" else 128
        if not isinstance(value, str) or not value.strip() or len(value) > maximum:
            fields.append({"field": f"payload.{key}", "message": f"必须是 1 到 {maximum} 字符的字符串"})
    if fields:
        raise GameActionError("VALIDATION_FAILED", "组队动作参数无效", 422, fields)


def _membership(connection: sqlite3.Connection, character_id: str):
    return connection.execute("""
        SELECT p.id, p.captain_character_id, p.version, p.status,
               pm.role, pm.character_id
        FROM party_members AS pm
        JOIN parties AS p ON p.id = pm.party_id
        WHERE pm.character_id = ? AND p.status = 'active'
    """, (character_id,)).fetchone()


def _party(connection: sqlite3.Connection, party_id: str):
    return connection.execute(
        "SELECT id, captain_character_id, version, status FROM parties WHERE id = ?",
        (party_id,),
    ).fetchone()


def _require_membership(connection: sqlite3.Connection, character_id: str):
    membership = _membership(connection, character_id)
    if membership is None:
        _fail("PARTY_NOT_FOUND", "当前角色没有队伍", 404)
    return membership


def _require_no_membership(connection: sqlite3.Connection, character_id: str) -> None:
    if _membership(connection, character_id) is not None:
        _fail("PARTY_ALREADY_JOINED", "当前角色已经在一支队伍中")
    if has_active_party_quest(connection, character_id):
        _fail("PARTY_QUEST_IN_PROGRESS", "当前角色仍在进行组队任务，不能加入新队伍")


def _party_has_active_quest(connection: sqlite3.Connection, party_id: str) -> bool:
    return connection.execute("""
        SELECT 1 FROM party_quest_instances WHERE party_id = ? AND status = 'active'
    """, (party_id,)).fetchone() is not None


def _require_captain(membership) -> None:
    if membership["role"] != "captain":
        _fail("PARTY_PERMISSION_DENIED", "只有队长可以处理这项操作", 403)


def _check_version(expected: int, actual: int) -> None:
    if expected != actual:
        _fail("PARTY_VERSION_CONFLICT", "队伍状态已变化，请刷新组队页面后重试")


def _member_count(connection: sqlite3.Connection, party_id: str) -> int:
    return connection.execute(
        "SELECT COUNT(*) FROM party_members WHERE party_id = ?", (party_id,),
    ).fetchone()[0]


def _require_space(connection: sqlite3.Connection, party_id: str) -> None:
    if _member_count(connection, party_id) >= MAX_PARTY_MEMBERS:
        _fail("PARTY_FULL", "队伍已满，最多 4 人（含队长）")


def _record_event(
    connection: sqlite3.Connection,
    party_id: str,
    event_type: str,
    actor_id: str | None,
    target_id: str | None,
    detail: dict | None = None,
) -> None:
    connection.execute("""
        INSERT INTO party_events
        (party_id, event_type, actor_character_id, target_character_id, detail_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (party_id, event_type, actor_id, target_id,
          json.dumps(detail or {}, ensure_ascii=False, sort_keys=True), utc_now()))


def _bump_party(connection: sqlite3.Connection, party_id: str) -> int:
    connection.execute(
        "UPDATE parties SET version = version + 1, updated_at = ? WHERE id = ? AND status = 'active'",
        (utc_now(), party_id),
    )
    return connection.execute("SELECT version FROM parties WHERE id = ?", (party_id,)).fetchone()[0]


def _load_pending_request(connection: sqlite3.Connection, request_id: str):
    return connection.execute("""
        SELECT r.id, r.party_id, r.request_type, r.requester_character_id,
               r.target_character_id, r.status, p.captain_character_id,
               p.version, p.status AS party_status
        FROM party_requests AS r
        JOIN parties AS p ON p.id = r.party_id
        WHERE r.id = ?
    """, (request_id,)).fetchone()


def _cancel_other_requests(connection: sqlite3.Connection, character_id: str, except_id: str) -> None:
    connection.execute("""
        UPDATE party_requests
        SET status = 'cancelled', resolved_at = ?
        WHERE status = 'pending' AND id != ?
          AND (requester_character_id = ? OR target_character_id = ?)
    """, (utc_now(), except_id, character_id, character_id))


def _execute_action(
    connection: sqlite3.Connection,
    character_id: str,
    action: str,
    expected_version: int,
    payload: dict,
) -> dict:
    if action == "party.create":
        if expected_version != 0:
            _fail("PARTY_VERSION_CONFLICT", "创建队伍前请刷新组队页面")
        _require_no_membership(connection, character_id)
        now = utc_now()
        party_id = str(uuid.uuid4())
        connection.execute("""
            INSERT INTO parties (id, captain_character_id, status, version, created_at, updated_at)
            VALUES (?, ?, 'active', 1, ?, ?)
        """, (party_id, character_id, now, now))
        connection.execute("""
            INSERT INTO party_members (party_id, character_id, role, joined_at)
            VALUES (?, ?, 'captain', ?)
        """, (party_id, character_id, now))
        connection.execute("""
            UPDATE party_requests SET status = 'cancelled', resolved_at = ?
            WHERE status = 'pending' AND (requester_character_id = ? OR target_character_id = ?)
        """, (now, character_id, character_id))
        _record_event(connection, party_id, "party.created", character_id, character_id)
        return {"party_id": party_id, "party_version": 1, "member_count": 1, "status": "active"}

    if action == "party.quest.start":
        membership = _require_membership(connection, character_id)
        _check_version(expected_version, membership["version"])
        _require_captain(membership)
        result = start_party_quest(connection, membership["id"], character_id, payload, utc_now())
        return result

    if action == "party.quest.cancel":
        membership = _require_membership(connection, character_id)
        _check_version(expected_version, membership["version"])
        _require_captain(membership)
        quest_id = cancel_party_quest(connection, membership["id"], payload["party_quest_id"], utc_now())
        version = _bump_party(connection, membership["id"])
        _record_event(connection, membership["id"], "party.quest_cancelled", character_id, None,
                      {"party_quest_id": quest_id})
        return {"party_id": membership["id"], "party_quest_id": quest_id,
                "party_version": version, "status": "cancelled"}

    if action == "party.apply":
        _require_no_membership(connection, character_id)
        party = _party(connection, payload["party_id"])
        if party is None or party["status"] != "active":
            _fail("PARTY_NOT_FOUND", "队伍不存在或已解散", 404)
        _check_version(expected_version, party["version"])
        if _party_has_active_quest(connection, party["id"]):
            _fail("PARTY_QUEST_IN_PROGRESS", "任务开始后不能加入队伍")
        _require_space(connection, party["id"])
        pending = connection.execute("""
            SELECT id FROM party_requests WHERE party_id = ? AND status = 'pending'
              AND ((request_type = 'invitation' AND target_character_id = ?)
                OR (request_type = 'application' AND requester_character_id = ?))
        """, (party["id"], character_id, character_id)).fetchone()
        if pending:
            _fail("PARTY_REQUEST_PENDING", "当前已有这支队伍的待处理请求")
        request_id = str(uuid.uuid4())
        now = utc_now()
        connection.execute("""
            INSERT INTO party_requests
            (id, party_id, request_type, requester_character_id, target_character_id, status, created_at)
            VALUES (?, ?, 'application', ?, ?, 'pending', ?)
        """, (request_id, party["id"], character_id, party["captain_character_id"], now))
        version = _bump_party(connection, party["id"])
        _record_event(connection, party["id"], "party.application_submitted",
                      character_id, party["captain_character_id"], {"request_id": request_id})
        return {"party_id": party["id"], "party_version": version,
                "request_id": request_id, "status": "pending"}

    if action in ("party.invite", "party.leave"):
        membership = _require_membership(connection, character_id)
        _check_version(expected_version, membership["version"])
        if action == "party.invite":
            _require_captain(membership)
            if _party_has_active_quest(connection, membership["id"]):
                _fail("PARTY_QUEST_IN_PROGRESS", "任务开始后不能邀请队员")
            target_id = payload["target_character_id"]
            target = connection.execute("SELECT id FROM characters WHERE id = ?", (target_id,)).fetchone()
            if target is None:
                _fail("CHARACTER_NOT_FOUND", "目标角色不存在", 404)
            if target_id == character_id:
                _fail("VALIDATION_FAILED", "不能邀请自己的角色", 422)
            _require_space(connection, membership["id"])
            if _membership(connection, target_id):
                _fail("PARTY_ALREADY_JOINED", "目标角色已经加入一支队伍")
            if has_active_party_quest(connection, target_id):
                _fail("PARTY_QUEST_IN_PROGRESS", "目标角色仍在进行组队任务")
            pending = connection.execute("""
                SELECT id FROM party_requests WHERE party_id = ? AND status = 'pending'
                  AND ((request_type = 'invitation' AND target_character_id = ?)
                    OR (request_type = 'application' AND requester_character_id = ?))
            """, (membership["id"], target_id, target_id)).fetchone()
            if pending:
                _fail("PARTY_REQUEST_PENDING", "当前已有该角色的待处理请求")
            request_id = str(uuid.uuid4())
            now = utc_now()
            connection.execute("""
                INSERT INTO party_requests
                (id, party_id, request_type, requester_character_id, target_character_id, status, created_at)
                VALUES (?, ?, 'invitation', ?, ?, 'pending', ?)
            """, (request_id, membership["id"], character_id, target_id, now))
            version = _bump_party(connection, membership["id"])
            _record_event(connection, membership["id"], "party.invitation_sent",
                          character_id, target_id, {"request_id": request_id})
            return {"party_id": membership["id"], "party_version": version,
                    "request_id": request_id, "status": "pending"}

        mark_party_quest_member_left(connection, character_id, utc_now())
        if membership["role"] == "captain":
            now = utc_now()
            connection.execute("""
                UPDATE parties SET status = 'dissolved', version = version + 1,
                    updated_at = ?, dissolved_at = ? WHERE id = ? AND status = 'active'
            """, (now, now, membership["id"]))
            connection.execute("UPDATE party_requests SET status = 'cancelled', resolved_at = ? WHERE party_id = ? AND status = 'pending'",
                               (now, membership["id"]))
            _record_event(connection, membership["id"], "party.dissolved", character_id, None)
            connection.execute("DELETE FROM party_members WHERE party_id = ?", (membership["id"],))
            return {"party_id": membership["id"], "party_version": membership["version"] + 1,
                    "status": "dissolved"}

        connection.execute(
            "DELETE FROM party_members WHERE party_id = ? AND character_id = ?",
            (membership["id"], character_id),
        )
        now = utc_now()
        connection.execute("""
            UPDATE party_requests SET status = 'cancelled', resolved_at = ?
            WHERE status = 'pending' AND (requester_character_id = ? OR target_character_id = ?)
        """, (now, character_id, character_id))
        version = _bump_party(connection, membership["id"])
        _record_event(connection, membership["id"], "party.member_left", character_id, character_id)
        return {"party_id": membership["id"], "party_version": version, "status": "left"}

    request = _load_pending_request(connection, payload["request_id"])
    if request is None or request["status"] != "pending" or request["party_status"] != "active":
        _fail("PARTY_REQUEST_NOT_FOUND", "待处理的组队请求不存在", 404)
    party = _party(connection, request["party_id"])
    _check_version(expected_version, party["version"])
    if request["request_type"] == "invitation":
        if request["target_character_id"] != character_id:
            _fail("PARTY_PERMISSION_DENIED", "只有受邀角色可以处理这条邀请", 403)
        joiner_id = request["target_character_id"]
    else:
        if request["target_character_id"] != character_id:
            _fail("PARTY_PERMISSION_DENIED", "只有队长可以处理这条入队申请", 403)
        joiner_id = request["requester_character_id"]
        membership = _require_membership(connection, character_id)
        _require_captain(membership)

    if action == "party.request.accept" and _party_has_active_quest(connection, request["party_id"]):
        _fail("PARTY_QUEST_IN_PROGRESS", "任务开始后不能加入队伍")
    if action == "party.request.accept" and has_active_party_quest(connection, joiner_id):
        _fail("PARTY_QUEST_IN_PROGRESS", "该角色仍在进行组队任务")

    if action == "party.request.reject":
        now = utc_now()
        connection.execute(
            "UPDATE party_requests SET status = 'rejected', resolved_at = ? WHERE id = ? AND status = 'pending'",
            (now, request["id"]),
        )
        version = _bump_party(connection, request["party_id"])
        _record_event(connection, request["party_id"], "party.request_rejected",
                      character_id, joiner_id, {"request_id": request["id"], "request_type": request["request_type"]})
        return {"party_id": request["party_id"], "party_version": version,
                "request_id": request["id"], "status": "rejected"}

    if _membership(connection, joiner_id):
        _fail("PARTY_ALREADY_JOINED", "该角色已经加入一支队伍")
    _require_space(connection, request["party_id"])
    now = utc_now()
    connection.execute("""
        INSERT INTO party_members (party_id, character_id, role, joined_at)
        VALUES (?, ?, 'member', ?)
    """, (request["party_id"], joiner_id, now))
    connection.execute(
        "UPDATE party_requests SET status = 'accepted', resolved_at = ? WHERE id = ? AND status = 'pending'",
        (now, request["id"]),
    )
    _cancel_other_requests(connection, joiner_id, request["id"])
    version = _bump_party(connection, request["party_id"])
    _record_event(connection, request["party_id"], "party.member_joined",
                  character_id, joiner_id, {"request_id": request["id"], "request_type": request["request_type"]})
    return {"party_id": request["party_id"], "party_version": version,
            "request_id": request["id"], "member_count": _member_count(connection, request["party_id"]),
            "status": "accepted"}


def execute_party_action(
    connection: sqlite3.Connection,
    character_id: str,
    owner_id: str,
    body: object,
    idempotency_key: str,
) -> dict:
    action, expected_version, payload = _validate_body(body)
    _validate_payload(action, payload)
    body_hash = _body_hash(body)
    connection.execute("BEGIN IMMEDIATE")
    try:
        if load_owned_character(connection, character_id, owner_id) is None:
            _fail("CHARACTER_NOT_FOUND", "角色不存在", 404)
        existing = connection.execute("""
            SELECT request_hash, response_json FROM party_action_requests
            WHERE character_id = ? AND idempotency_key = ?
        """, (character_id, idempotency_key)).fetchone()
        if existing:
            if existing["request_hash"] != body_hash:
                _fail("IDEMPOTENCY_KEY_REUSED", "同一幂等键不能用于不同组队动作")
            response = json.loads(existing["response_json"])
            connection.commit()
            return response

        if connection.execute("""
            SELECT 1 FROM game_states WHERE character_id = ?
            AND (active_run_id IS NOT NULL OR active_battle_id IS NOT NULL)
        """, (character_id,)).fetchone():
            _fail("ADVENTURE_IN_PROGRESS", "请先结束当前行动或战斗")
        result = _execute_action(connection, character_id, action, expected_version, payload)
        response = {"ok": True, "result": result}
        connection.execute("""
            INSERT INTO party_action_requests
            (character_id, idempotency_key, request_hash, response_json, created_at)
            VALUES (?, ?, ?, ?, ?)
        """, (character_id, idempotency_key, body_hash,
              json.dumps(response, ensure_ascii=False, separators=(",", ":")), utc_now()))
        connection.commit()
        return response
    except Exception:
        connection.rollback()
        raise


def party_view(connection: sqlite3.Connection, character_id: str) -> dict:
    membership = _membership(connection, character_id)
    party_result = None
    if membership:
        members = connection.execute("""
            SELECT m.character_id, c.name, m.role, m.joined_at
            FROM party_members AS m JOIN characters AS c ON c.id = m.character_id
            WHERE m.party_id = ? ORDER BY CASE m.role WHEN 'captain' THEN 0 ELSE 1 END, m.joined_at, m.character_id
        """, (membership["id"],)).fetchall()
        party_result = {
            "id": membership["id"], "version": membership["version"],
            "captain_character_id": membership["captain_character_id"],
            "is_captain": membership["role"] == "captain",
            "members": [{"character_id": row["character_id"], "name": row["name"],
                         "role": row["role"], "joined_at": row["joined_at"]} for row in members],
            "member_count": len(members), "member_limit": MAX_PARTY_MEMBERS,
        }

    requests = connection.execute("""
        SELECT r.id, r.party_id, r.request_type, r.requester_character_id,
               r.target_character_id, r.created_at, p.version AS party_version,
               p.captain_character_id, requester.name AS requester_name,
               target.name AS target_name, captain.name AS captain_name
        FROM party_requests AS r
        JOIN parties AS p ON p.id = r.party_id
        JOIN characters AS requester ON requester.id = r.requester_character_id
        JOIN characters AS target ON target.id = r.target_character_id
        JOIN characters AS captain ON captain.id = p.captain_character_id
        WHERE r.status = 'pending' AND p.status = 'active'
          AND ((r.request_type = 'invitation' AND r.target_character_id = ?)
            OR (r.request_type = 'application' AND r.target_character_id = ?))
        ORDER BY r.created_at, r.id
    """, (character_id, character_id)).fetchall()
    pending = [{
        "id": row["id"], "party_id": row["party_id"], "type": row["request_type"],
        "party_version": row["party_version"], "requester_character_id": row["requester_character_id"],
        "target_character_id": row["target_character_id"], "requester_name": row["requester_name"],
        "target_name": row["target_name"], "captain_name": row["captain_name"],
        "created_at": row["created_at"],
    } for row in requests]

    sent = connection.execute("""
        SELECT r.id, r.party_id, r.request_type, r.target_character_id, r.created_at,
               p.version AS party_version, target.name AS target_name
        FROM party_requests AS r JOIN parties AS p ON p.id = r.party_id
        JOIN characters AS target ON target.id = r.target_character_id
        WHERE r.status = 'pending' AND p.status = 'active' AND r.requester_character_id = ?
        ORDER BY r.created_at, r.id
    """, (character_id,)).fetchall()
    outgoing = [{
        "id": row["id"], "party_id": row["party_id"], "type": row["request_type"],
        "target_character_id": row["target_character_id"], "target_name": row["target_name"],
        "party_version": row["party_version"], "created_at": row["created_at"],
    } for row in sent]
    available = []
    if membership and membership["role"] == "captain":
        available = startable_party_quests(connection, membership["id"])
    return {"party": party_result, "requests": pending, "outgoing_requests": outgoing,
            "party_quests": party_quest_view(connection, character_id),
            "available_party_quests": available}


def party_preview(connection: sqlite3.Connection, party_id: str) -> dict:
    row = connection.execute("""
        SELECT p.id, p.version, p.captain_character_id, c.name AS captain_name,
               (SELECT COUNT(*) FROM party_members AS m WHERE m.party_id = p.id) AS member_count
        FROM parties AS p JOIN characters AS c ON c.id = p.captain_character_id
        WHERE p.id = ? AND p.status = 'active'
    """, (party_id,)).fetchone()
    if row is None:
        _fail("PARTY_NOT_FOUND", "队伍不存在或已解散", 404)
    return {
        "id": row["id"], "version": row["version"],
        "captain_name": row["captain_name"], "member_count": row["member_count"],
        "member_limit": MAX_PARTY_MEMBERS,
        "joining_locked": _party_has_active_quest(connection, party_id),
    }
