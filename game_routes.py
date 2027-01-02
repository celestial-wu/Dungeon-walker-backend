"""Authenticated adventure state and action endpoints."""

from __future__ import annotations

import re
from contextlib import closing

from flask import Blueprint, current_app, jsonify, request, session

try:
    from .adventure_service import adventure_view
    from .site_service import site_options
    from .recovery_service import recovery_view
    from .game_state import state_with_hp_maximum
    from .auth import login_required
    from .battle_service import battle_report_page, battle_view
    from .board_service import board_page
    from .csrf import csrf_is_valid, csrf_token
    from .currency_service import CurrencyError, coin_counts, ensure_wallet
    from .economy_service import economy_catalog, initial_asset_receipt
    from .equipment_service import load_equipment
    from .inventory_service import InventoryError, capacity_summary
    from .db import connect_db
    from .game_service import GameActionError, bank_is_accessible, execute_action, travel_options
    from .game_state import (
        ensure_game_state, load_container_stacks, load_inventory_stacks, load_owned_character, load_owned_inventory_summary,
        serialize_currency, serialize_game_state, serialize_inventory_stack, serialize_item_catalog, serialize_log,
    )
    from .location_service import location_guide
    from .http_utils import error_response
    from .quest_service import quest_list
    from .mail_service import inbox_page
    from .reward_service import pending_loot
    from .party_service import execute_party_action, party_preview, party_view
except ImportError:
    from adventure_service import adventure_view
    from site_service import site_options
    from recovery_service import recovery_view
    from game_state import state_with_hp_maximum
    from auth import login_required
    from battle_service import battle_report_page, battle_view
    from board_service import board_page
    from csrf import csrf_is_valid, csrf_token
    from currency_service import CurrencyError, coin_counts, ensure_wallet
    from economy_service import economy_catalog, initial_asset_receipt
    from equipment_service import load_equipment
    from inventory_service import InventoryError, capacity_summary
    from db import connect_db
    from game_service import GameActionError, bank_is_accessible, execute_action, travel_options
    from game_state import (
        ensure_game_state, load_container_stacks, load_inventory_stacks, load_owned_character, load_owned_inventory_summary,
        serialize_currency, serialize_game_state, serialize_inventory_stack, serialize_item_catalog, serialize_log,
    )
    from location_service import location_guide
    from http_utils import error_response
    from quest_service import quest_list
    from mail_service import inbox_page
    from reward_service import pending_loot
    from party_service import execute_party_action, party_preview, party_view


game_api_bp = Blueprint("game_api", __name__)


@game_api_bp.errorhandler(CurrencyError)
@game_api_bp.errorhandler(InventoryError)
@game_api_bp.errorhandler(GameActionError)
def game_error(error):
    return error_response(error.code, error.message, error.status, getattr(error, "fields", []))


@game_api_bp.get("/api/v1/game/<character_id>/party")
@login_required
def get_party(character_id: str):
    if request.args:
        return error_response("VALIDATION_FAILED", "组队查询不接受查询参数", 422)
    with closing(connect_db(current_app)) as connection:
        connection.execute("BEGIN")
        character = load_owned_character(connection, character_id, session["user_id"])
        if character is None:
            return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
        result = party_view(connection, character_id)
    response = jsonify(result)
    response.cache_control.no_store = True
    return response


@game_api_bp.get("/api/v1/game/<character_id>/party/lookup/<party_id>")
@login_required
def get_party_preview(character_id: str, party_id: str):
    if request.args:
        return error_response("VALIDATION_FAILED", "队伍预览不接受查询参数", 422)
    with closing(connect_db(current_app)) as connection:
        connection.execute("BEGIN")
        character = load_owned_character(connection, character_id, session["user_id"])
        if character is None:
            return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
        result = party_preview(connection, party_id)
    response = jsonify({"party": result})
    response.cache_control.no_store = True
    return response


@game_api_bp.post("/api/v1/game/<character_id>/party/actions")
@login_required
def party_action(character_id: str):
    if not csrf_is_valid():
        return error_response("CSRF_FAILED", "缺少或无效的 CSRF token", 403)
    if not request.is_json:
        return error_response("INVALID_JSON", "请求必须使用 application/json", 400)
    payload = request.get_json(silent=True)
    if payload is None:
        return error_response("INVALID_JSON", "请求体不是有效 JSON", 400)
    idempotency_key = request.headers.get("Idempotency-Key", "")
    if not idempotency_key.strip() or len(idempotency_key) > 128:
        return error_response("VALIDATION_FAILED", "必须提供 1 到 128 字符的 Idempotency-Key", 422)
    with closing(connect_db(current_app)) as connection:
        response = execute_party_action(
            connection, character_id, session["user_id"], payload, idempotency_key.strip(),
        )
    return jsonify(response)


@game_api_bp.get("/api/v1/game/<character_id>/economy")
@login_required
def get_economy(character_id: str):
    if request.args:
        return error_response("VALIDATION_FAILED", "经济目录不接受查询参数", 422)
    with closing(connect_db(current_app)) as connection:
        connection.execute("BEGIN")
        character = load_owned_character(connection, character_id, session["user_id"])
        if not character:
            return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
        state = connection.execute(
            "SELECT state_version, current_location_id FROM game_states WHERE character_id = ?",
            (character_id,),
        ).fetchone()
        catalog = economy_catalog(connection, character, state["current_location_id"] if state else "camp")
        return jsonify({"state_version": state["state_version"] if state else 1, **catalog})


def _page_args(label: str) -> tuple[str | None, int]:
    if any(key not in ("before", "limit") or len(values) != 1 for key, values in request.args.lists()):
        raise GameActionError("VALIDATION_FAILED", f"{label}只接受单个 before 和 limit 参数", 422)
    limit = request.args.get("limit", "20")
    if not re.fullmatch(r"[0-9]{1,3}", limit) or not 1 <= int(limit) <= 100:
        raise GameActionError("VALIDATION_FAILED", f"{label}分页数量必须为 1 到 100 之间的整数", 422)
    return request.args.get("before"), int(limit)


@game_api_bp.get("/api/v1/game/<character_id>/battle")
@login_required
def get_battle(character_id: str):
    if request.args:
        return error_response("VALIDATION_FAILED", "战斗查询不接受额外参数", 422)
    with closing(connect_db(current_app)) as connection:
        connection.execute("BEGIN")
        state = connection.execute("""
            SELECT COALESCE(s.state_version, 1) AS version, COALESCE(s.current_location_id, 'camp') AS location_id
            FROM characters c LEFT JOIN game_states s ON s.character_id = c.id
            WHERE c.id = ? AND c.owner_id = ?
        """, (character_id, session["user_id"])).fetchone()
        if state is None:
            return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
        view = battle_view(connection, character_id, state["location_id"])
    response = jsonify({"state_version": state["version"], **view})
    response.cache_control.no_store = True
    return response


@game_api_bp.get("/api/v1/game/<character_id>/battle/<battle_id>/report")
@login_required
def get_battle_report(character_id: str, battle_id: str):
    before, limit = _page_args("战斗战报")
    with closing(connect_db(current_app)) as connection:
        connection.execute("BEGIN")
        owner = connection.execute("""
            SELECT COALESCE(s.state_version, 1) AS version
            FROM characters c LEFT JOIN game_states s ON s.character_id = c.id
            WHERE c.id = ? AND c.owner_id = ?
        """, (character_id, session["user_id"])).fetchone()
        if owner is None:
            return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
        report = battle_report_page(connection, character_id, battle_id, before, limit)
    response = jsonify({"state_version": owner["version"], **report})
    response.cache_control.no_store = True
    return response


@game_api_bp.get("/api/v1/game/<character_id>/board")
@login_required
def get_board(character_id: str):
    before, limit = _page_args("公告板")
    with closing(connect_db(current_app)) as connection:
        state = connection.execute("""
            SELECT COALESCE(s.state_version, 1) AS version, COALESCE(s.current_location_id, 'camp') AS location_id
            FROM characters c LEFT JOIN game_states s ON s.character_id = c.id
            WHERE c.id = ? AND c.owner_id = ?
        """, (character_id, session["user_id"])).fetchone()
    if state is None:
        return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
    page = board_page(state["location_id"], before, limit)
    response = jsonify({"state_version": state["version"], **page})
    response.cache_control.no_store = True
    return response


@game_api_bp.get("/api/v1/game/<character_id>/mail")
@login_required
def get_mail(character_id: str):
    before, limit = _page_args("邮箱")
    with closing(connect_db(current_app)) as connection:
        connection.execute("BEGIN")
        owner = connection.execute("""
            SELECT COALESCE(s.state_version, 1) AS version FROM characters c
            LEFT JOIN game_states s ON s.character_id = c.id
            WHERE c.id = ? AND c.owner_id = ?
        """, (character_id, session["user_id"])).fetchone()
        if owner is None:
            return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
        page = inbox_page(connection, character_id, before, limit)
    return jsonify({"state_version": owner["version"], **page})


@game_api_bp.get("/api/v1/game/<character_id>/rewards")
@login_required
def get_pending_rewards(character_id: str):
    before, limit = _page_args("待领战利品")
    with closing(connect_db(current_app)) as connection:
        connection.execute("BEGIN")
        summary = load_owned_inventory_summary(connection, character_id, session["user_id"])
        if not summary:
            return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
        page = pending_loot(connection, character_id, before, limit)
    response = jsonify({"state_version": summary["state_version"], **page})
    response.cache_control.no_store = True
    return response


@game_api_bp.get("/api/v1/game/<character_id>/quests")
@login_required
def get_quests(character_id: str):
    if request.args:
        return error_response("VALIDATION_FAILED", "任务列表不接受查询参数", 422)
    with closing(connect_db(current_app)) as connection:
        connection.execute("BEGIN")
        character = load_owned_character(connection, character_id, session["user_id"])
        if not character:
            return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
        state = connection.execute(
            "SELECT state_version, current_location_id FROM game_states WHERE character_id = ?",
            (character_id,),
        ).fetchone()
        quests = quest_list(connection, character, state["current_location_id"] if state else "camp")
        return jsonify({"state_version": state["state_version"] if state else 1, "quests": quests})


@game_api_bp.get("/api/v1/game/<character_id>/sites")
@login_required
def get_sites(character_id: str):
    if request.args:
        return error_response("VALIDATION_FAILED", "探索点查询以角色当前位置为准", 422)
    with closing(connect_db(current_app)) as connection:
        connection.execute("BEGIN")
        character = load_owned_character(connection, character_id, session["user_id"])
        if not character:
            return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
        state = connection.execute("SELECT * FROM game_states WHERE character_id = ?", (character_id,)).fetchone()
        state = state or {"state_version": 1, "current_location_id": "camp", "hp_current": 1, "injuries": 0}
        sites = site_options(connection, character, state)
    response = jsonify({"state_version": state["state_version"], "location_id": state["current_location_id"],
                        "sites": sites})
    response.cache_control.no_store = True
    return response


@game_api_bp.get("/api/v1/game/<character_id>/travel")
@login_required
def get_travel(character_id: str):
    if request.args:
        return error_response("VALIDATION_FAILED", "旅行路线不接受查询参数", 422)
    with closing(connect_db(current_app)) as connection:
        state = connection.execute(
            """
            SELECT COALESCE(s.state_version, 1) AS state_version,
                   COALESCE(s.current_location_id, 'camp') AS origin,
                   COALESCE(s.time_of_day, 'day') AS time_of_day
            FROM characters AS c
            LEFT JOIN game_states AS s ON s.character_id = c.id
            WHERE c.id = ? AND c.owner_id = ?
            """,
            (character_id, session["user_id"]),
        ).fetchone()
    if state is None:
        return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
    return jsonify({
        "state_version": state["state_version"],
        "routes": travel_options(state["origin"], state["time_of_day"]),
    })


@game_api_bp.get("/api/v1/game/<character_id>/bank")
@login_required
def get_bank(character_id: str):
    if request.args:
        return error_response("VALIDATION_FAILED", "银行查询不接受查询参数", 422)
    with closing(connect_db(current_app)) as connection:
        connection.execute("BEGIN")
        character = load_owned_character(connection, character_id, session["user_id"])
        if character is None:
            return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
        summary = connection.execute(
            """
            SELECT state_version, current_location_id
            FROM game_states
            WHERE character_id = ?
            UNION ALL
            SELECT 1, 'camp'
            WHERE NOT EXISTS (
                SELECT 1 FROM game_states WHERE character_id = ?
            )
            LIMIT 1
            """,
            (character_id, character_id),
        ).fetchone()
        if not bank_is_accessible(summary["current_location_id"]):
            return error_response("ACTION_NOT_ALLOWED", "当前地点无法访问银行", 409)
        rows = load_container_stacks(connection, character_id, "bank")
        capacity = capacity_summary(connection, character_id, "bank", all_rows=rows)
    return jsonify({
        "state_version": summary["state_version"],
        "container_id": "bank",
        "total_stacks": len(rows),
        "capacity": capacity,
        "bank": [serialize_inventory_stack(row) for row in rows],
    })


def _log_page(connection, character_id):
    """Fetch one chronological window. An earlier page never advances a client's live cursor."""
    args = request.args
    modes = [key for key in ("log_after", "log_before", "log_latest") if key in args]
    if len(modes) > 1 or any(len(args.getlist(key)) > 1 for key in (*modes, "log_limit")):
        raise GameActionError("VALIDATION_FAILED", "日志查询只能使用一种游标，参数不可重复", 422)
    mode = modes[0] if modes else "log_after"
    cursor = args.get(mode, "0")
    limit = args.get("log_limit", "100")
    if (not re.fullmatch(r"[0-9]{1,19}", cursor) or int(cursor) > 2**63 - 1
            or not re.fullmatch(r"[0-9]{1,3}", limit) or not 1 <= int(limit) <= 100
            or mode == "log_latest" and cursor != "1"):
        raise GameActionError("VALIDATION_FAILED", "日志游标或数量超出范围", 422)
    anchor, size = int(cursor), int(limit)
    if mode == "log_before" and not connection.execute(
        "SELECT 1 FROM game_logs WHERE character_id = ? AND id = ?", (character_id, anchor)
    ).fetchone():
        raise GameActionError("VALIDATION_FAILED", "找不到该角色的历史日志游标", 422)
    reverse = mode != "log_after"
    where = {"log_after": "id > ?", "log_before": "id < ?", "log_latest": "id > ?"}[mode]
    if mode == "log_latest":
        anchor = 0
    rows = connection.execute(
        f"SELECT * FROM game_logs WHERE character_id = ? AND {where} "
        f"ORDER BY id {'DESC' if reverse else 'ASC'} LIMIT ?",
        (character_id, anchor, size + 1),
    ).fetchall()
    more = len(rows) > size
    rows = rows[:size]
    if reverse:
        rows.reverse()
    return {
        "logs": [serialize_log(row) for row in rows],
        "next_log_cursor": rows[-1]["id"] if rows else anchor,
        "previous_log_cursor": rows[0]["id"] if reverse and more else None,
        "has_newer_logs": not reverse and more,
    }


@game_api_bp.get("/api/v1/game/<character_id>/state")
@login_required
def get_game_state(character_id: str):
    include_inventory = request.args.get("include_inventory", "1")
    if include_inventory not in ("0", "1") or len(request.args.getlist("include_inventory")) > 1:
        return error_response("VALIDATION_FAILED", "include_inventory 必须是 0 或 1", 422)
    if request.args.getlist("include_guide") not in ([], ["0"], ["1"]):
        return error_response("VALIDATION_FAILED", "include_guide 必须是 0 或 1", 422)
    with closing(connect_db(current_app)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        character = load_owned_character(connection, character_id, session["user_id"])
        if not character:
            connection.rollback()
            return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
        state = ensure_game_state(connection, character)
        currency_copper = ensure_wallet(connection, character_id)
        denominations = coin_counts(connection, character_id, currency_copper)
        equipment = load_equipment(connection, character_id)
        inventory = load_inventory_stacks(connection, character_id) if include_inventory == "1" else None
        page = _log_page(connection, character_id)
        snapshot = serialize_game_state(character, state, inventory, currency_copper,
                                        denominations=denominations, equipment=equipment)
        if request.args.get("include_guide") == "1":
            snapshot["guide"] = location_guide(connection, character, state)
            snapshot["recovery"] = recovery_view(connection, character, state_with_hp_maximum(character, state))
        if request.args.get("include_guide") == "1" or ("active_run_id" in state.keys() and state["active_run_id"]):
            snapshot["adventure"] = adventure_view(connection, character, state, current_app.config.get("GAME_CLOCK"))
        connection.commit()
    response = jsonify({"csrf_token": csrf_token(), "state": snapshot, **page})
    response.cache_control.no_store = True
    return response


@game_api_bp.get("/api/v1/game/<character_id>/item-catalog")
@login_required
def get_item_catalog(character_id: str):
    if request.args:
        return error_response("VALIDATION_FAILED", "物品目录不接受查询参数", 422)
    with closing(connect_db(current_app)) as connection:
        if load_owned_character(connection, character_id, session["user_id"]) is None:
            return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)
    return jsonify(serialize_item_catalog())


@game_api_bp.get("/api/v1/game/<character_id>/inventory")
@login_required
def get_inventory(character_id: str):
    if any(key not in ("limit", "after") or len(values) != 1 for key, values in request.args.lists()):
        return error_response("VALIDATION_FAILED", "背包查询只接受单个 limit 和 after 参数", 422)
    limit_text = request.args.get("limit", "50")
    if not re.fullmatch(r"[0-9]{1,3}", limit_text) or not 1 <= int(limit_text) <= 100:
        return error_response("VALIDATION_FAILED", "背包分页数量必须是 1 到 100 之间的整数", 422)
    limit = int(limit_text)
    cursor = request.args.get("after")

    with closing(connect_db(current_app)) as connection:
        # Keep ownership, version, cursor position and page contents in one read snapshot.
        connection.execute("BEGIN")
        summary = load_owned_inventory_summary(connection, character_id, session["user_id"])
        if summary is None:
            return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)

        version = summary["state_version"]
        after = None
        if cursor is not None:
            cursor_version, _, stack_id = cursor.partition(":")
            if not re.fullmatch(r"[1-9][0-9]{0,18}", cursor_version) or not stack_id.strip() or len(stack_id) > 128:
                return error_response("VALIDATION_FAILED", "背包游标无效", 422)
            if cursor_version != str(version):
                return error_response("STATE_VERSION_CONFLICT", "角色状态已变化，请从第一页重新读取背包", 409)
            anchor = connection.execute(
                """
                SELECT slot_index FROM inventory_stacks
                WHERE id = ? AND character_id = ? AND container_id = 'inventory'
                """,
                (stack_id, character_id),
            ).fetchone()
            if anchor is None:
                return error_response("VALIDATION_FAILED", "背包游标无效", 422)
            after = (anchor["slot_index"], stack_id)
        rows = load_inventory_stacks(connection, character_id, after=after, limit=limit + 1)
        denominations = coin_counts(connection, character_id, summary["copper_total"])
        first_page = {}
        if after is None:
            initial_assets = initial_asset_receipt(connection, character_id)
            if initial_assets:
                first_page["initial_assets"] = initial_assets
            capacity = capacity_summary(
                connection, character_id, "inventory",
                all_rows=rows if len(rows) == summary["total_stacks"] else None,
            )
            if capacity:
                first_page["capacity"] = capacity

    has_more = len(rows) > limit
    return jsonify({
        "state_version": version,
        "currency": serialize_currency(summary["copper_total"], denominations),
        **first_page,
        "total_stacks": summary["total_stacks"],
        "inventory": [serialize_inventory_stack(row) for row in rows[:limit]],
        "has_more": has_more,
        "next_cursor": f"{version}:{rows[limit - 1]['id']}" if has_more else None,
    })


@game_api_bp.get("/api/v1/game/<character_id>/currency-ledger")
@login_required
def get_currency_ledger(character_id: str):
    try:
        limit = int(request.args.get("limit", "50"))
    except ValueError:
        return error_response("VALIDATION_FAILED", "流水数量必须是整数", 422)
    if limit < 1 or limit > 100:
        return error_response("VALIDATION_FAILED", "流水数量必须在 1 到 100 之间", 422)

    before = request.args.get("before")
    if before is not None and (not before.strip() or len(before) > 128):
        return error_response("VALIDATION_FAILED", "流水游标无效", 422)

    with closing(connect_db(current_app)) as connection:
        character = load_owned_character(connection, character_id, session["user_id"])
        if not character:
            return error_response("CHARACTER_NOT_FOUND", "角色不存在", 404)

        cursor_clause = ""
        parameters: list[object] = [character_id]
        if before is not None:
            anchor = connection.execute(
                """
                SELECT sequence FROM currency_ledger
                WHERE character_id = ? AND id = ?
                """,
                (character_id, before),
            ).fetchone()
            if anchor is None:
                return error_response("VALIDATION_FAILED", "流水游标无效", 422)
            cursor_clause = "AND sequence < ?"
            parameters.append(anchor["sequence"])
        parameters.append(limit + 1)
        rows = connection.execute(
            f"""
            SELECT id, delta_copper, balance_after, reason_code, created_at
            FROM currency_ledger
            WHERE character_id = ? {cursor_clause}
            ORDER BY sequence DESC
            LIMIT ?
            """,
            parameters,
        ).fetchall()

    has_more = len(rows) > limit
    entries = [
        {
            "id": row["id"],
            "delta_copper": row["delta_copper"],
            "balance_after": row["balance_after"],
            "reason_code": row["reason_code"],
            "created_at": row["created_at"],
        }
        for row in rows[:limit]
    ]
    return jsonify({
        "entries": entries,
        "has_more": has_more,
        "next_cursor": entries[-1]["id"] if has_more and entries else None,
    })


@game_api_bp.post("/api/v1/game/<character_id>/actions")
@login_required
def game_action(character_id: str):
    if not csrf_is_valid():
        return error_response("CSRF_FAILED", "缺少或无效的 CSRF token", 403)
    if not request.is_json:
        return error_response("INVALID_JSON", "请求必须使用 application/json", 400)
    payload = request.get_json(silent=True)
    if payload is None:
        return error_response("INVALID_JSON", "请求体不是有效 JSON", 400)
    idempotency_key = request.headers.get("Idempotency-Key", "")
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 128:
        return error_response("VALIDATION_FAILED", "必须提供 1 到 128 字符的 Idempotency-Key", 422)
    try:
        with closing(connect_db(current_app)) as connection:
            response = execute_action(
                connection,
                character_id,
                session["user_id"],
                payload,
                idempotency_key.strip(),
                random_source=current_app.config.get("GAME_RANDOM_SOURCE"),
                clock=current_app.config.get("GAME_CLOCK"),
            )
        return jsonify(response)
    except GameActionError as error:
        return error_response(error.code, error.message, error.status, error.fields)

