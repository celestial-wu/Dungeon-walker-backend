"""Transactional game action execution."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import secrets
import sqlite3
import uuid

try:
    from .adventure_service import advance_run, server_now_ms, settle_battle_run, start_legacy, start_run
    from .game_catalog import TRAVEL_VIA
    from .site_service import record_site
    from .recovery_service import apply_condition, execute_rest, first_aid, tick_effects
    from .battle_service import TURN_ACTIONS, execute_battle
    from .currency_service import CurrencyError, MAX_SQLITE_INTEGER, apply_currency_delta
    from .db import utc_now
    from .game_errors import GameActionError, validate_intent
    from .game_catalog import (
        BANK_RULES,
        EXPLORATION_ALLOWED_LOCATION_IDS,
        EXPLORATION_CURRENCY_REWARDS,
        EXPLORATION_ITEM_REWARDS,
        EXPLORATION_RULES,
        ITEM_CATALOG,
        ITEM_USE_RULES,
        MAX_INJURIES,
        REST_ALLOWED_LOCATION_IDS,
        REST_RULES,
        TIME_OF_DAY_NEXT,
        TRAVEL_LOCATIONS,
        TRAVEL_ROUTES,
        TRAVEL_RULES,
        item_heal_hp,
    )
    from .game_state import MAX_JS_SAFE_INTEGER, ensure_game_state, load_owned_character, state_with_hp_maximum
    from .equipment_service import change_equipment
    from .economy_service import CATALOGS, execute_economy
    from .inventory_service import InventoryError, check_capacity, consume_stack, require_unreserved
    from .progression_service import award_experience
    from .quest_service import execute_quest, record_exploration
    from .party_quest_service import claim_party_quest, record_party_exploration
    from .mail_service import execute_mail
    from .reward_service import claim_loot, deliver_loot, loot_text
except ImportError:
    from adventure_service import advance_run, server_now_ms, settle_battle_run, start_legacy, start_run
    from game_catalog import TRAVEL_VIA
    from site_service import record_site
    from recovery_service import apply_condition, execute_rest, first_aid, tick_effects
    from battle_service import TURN_ACTIONS, execute_battle
    from currency_service import CurrencyError, MAX_SQLITE_INTEGER, apply_currency_delta
    from db import utc_now
    from game_errors import GameActionError, validate_intent
    from game_catalog import (
        BANK_RULES,
        EXPLORATION_ALLOWED_LOCATION_IDS,
        EXPLORATION_CURRENCY_REWARDS,
        EXPLORATION_ITEM_REWARDS,
        EXPLORATION_RULES,
        ITEM_CATALOG,
        ITEM_USE_RULES,
        MAX_INJURIES,
        REST_ALLOWED_LOCATION_IDS,
        REST_RULES,
        TIME_OF_DAY_NEXT,
        TRAVEL_LOCATIONS,
        TRAVEL_ROUTES,
        TRAVEL_RULES,
        item_heal_hp,
    )
    from game_state import MAX_JS_SAFE_INTEGER, ensure_game_state, load_owned_character, state_with_hp_maximum
    from equipment_service import change_equipment
    from economy_service import CATALOGS, execute_economy
    from inventory_service import InventoryError, check_capacity, consume_stack, require_unreserved
    from progression_service import award_experience
    from quest_service import execute_quest, record_exploration
    from party_quest_service import claim_party_quest, record_party_exploration
    from mail_service import execute_mail
    from reward_service import claim_loot, deliver_loot, loot_text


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
    for name in sorted(set(payload) - {"action", "expected_state_version", "payload"}):
        fields.append({"field": name, "message": "字段不允许由客户端提交"})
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
    if not isinstance(tactic_id, str) or tactic_id not in valid_tactics or set(payload) != {"tactic_id"}:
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


def _execute_inventory_sort(connection: sqlite3.Connection, state: sqlite3.Row, payload: dict) -> dict:
    unknown_fields = sorted(set(payload) - {"stack_ids"})
    if unknown_fields:
        raise GameActionError(
            "VALIDATION_FAILED",
            "背包排序请求包含不支持的字段",
            422,
            [{"field": f"payload.{field}", "message": "字段不允许由客户端提交"} for field in unknown_fields],
        )

    requested_ids = payload.get("stack_ids")
    if not isinstance(requested_ids, list) or any(not isinstance(item, str) or not item for item in requested_ids):
        raise GameActionError(
            "VALIDATION_FAILED",
            "必须提交背包物品堆叠 ID 列表",
            422,
            [{"field": "payload.stack_ids", "message": "必须是字符串 ID 数组"}],
        )
    if len(set(requested_ids)) != len(requested_ids):
        raise GameActionError(
            "VALIDATION_FAILED",
            "背包排序列表不能包含重复堆叠",
            422,
            [{"field": "payload.stack_ids", "message": "每个堆叠 ID 只能出现一次"}],
        )

    rows = connection.execute(
        """
        SELECT id FROM inventory_stacks
        WHERE character_id = ? AND container_id = 'inventory'
        ORDER BY slot_index, id
        """,
        (state["character_id"],),
    ).fetchall()
    existing_ids = [row["id"] for row in rows]
    if set(requested_ids) != set(existing_ids):
        raise GameActionError(
            "VALIDATION_FAILED",
            "排序列表必须且只能包含当前角色背包中的全部堆叠",
            422,
            [{"field": "payload.stack_ids", "message": "存在缺失、额外或不属于当前背包的堆叠 ID"}],
        )
    if requested_ids == existing_ids:
        raise GameActionError("ACTION_NOT_ALLOWED", "背包顺序没有变化", 409)

    for slot_index, stack_id in enumerate(requested_ids):
        connection.execute(
            """
            UPDATE inventory_stacks
            SET slot_index = ?, updated_at = ?
            WHERE id = ? AND character_id = ? AND container_id = 'inventory'
            """,
            (slot_index, utc_now(), stack_id, state["character_id"]),
        )
    connection.execute(
        """
        UPDATE game_states
        SET state_version = state_version + 1, updated_at = ?
        WHERE character_id = ?
        """,
        (utc_now(), state["character_id"]),
    )
    return {"stack_ids": requested_ids}


def _load_inventory_selection(
    connection: sqlite3.Connection, character_id: str, payload: dict, operation: str,
) -> tuple[sqlite3.Row, int]:
    allowed_fields = {"stack_id", "quantity"}
    unknown_fields = sorted(set(payload) - allowed_fields)
    if unknown_fields:
        raise GameActionError(
            "VALIDATION_FAILED",
            f"{operation}请求包含不支持的字段",
            422,
            [{"field": f"payload.{field}", "message": "字段不允许由客户端提交"} for field in unknown_fields],
        )

    stack_id = payload.get("stack_id")
    if not isinstance(stack_id, str) or not stack_id.strip() or len(stack_id) > 128:
        raise GameActionError(
            "VALIDATION_FAILED",
            "必须提供有效的物品堆叠 ID",
            422,
            [{"field": "payload.stack_id", "message": "必须是 1 到 128 字符的字符串"}],
        )
    quantity = payload.get("quantity")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
        raise GameActionError(
            "VALIDATION_FAILED",
            f"{operation}数量必须是正整数",
            422,
            [{"field": "payload.quantity", "message": "必须是大于 0 的整数"}],
        )

    stack = connection.execute(
        """
        SELECT id, item_id, quantity
        FROM inventory_stacks
        WHERE id = ? AND character_id = ? AND container_id = 'inventory'
        """,
        (stack_id, character_id),
    ).fetchone()
    if stack is None:
        raise GameActionError("CONTENT_NOT_FOUND", "背包物品堆叠不存在", 404)
    if quantity > stack["quantity"]:
        raise GameActionError("INSUFFICIENT_ITEMS", "背包物品数量不足", 422)
    return stack, quantity


def _execute_inventory_drop(connection: sqlite3.Connection, state: dict, payload: dict) -> dict:
    stack, quantity = _load_inventory_selection(connection, state["character_id"], payload, "丢弃")
    remaining = consume_stack(connection, state["character_id"], stack, quantity)
    connection.execute(
        """
        UPDATE game_states
        SET state_version = state_version + 1, updated_at = ?
        WHERE character_id = ?
        """,
        (utc_now(), state["character_id"]),
    )
    item_name = ITEM_CATALOG.get(stack["item_id"], {}).get("name", stack["item_id"])
    return {
        "stack_id": stack["id"],
        "item_id": stack["item_id"],
        "quantity_dropped": quantity,
        "quantity_remaining": remaining,
        "stack_removed": remaining == 0,
        "message": f"你丢弃了{item_name} × {quantity}。",
    }


def _execute_inventory_use(connection: sqlite3.Connection, state: dict, payload: dict) -> dict:
    stack, quantity = _load_inventory_selection(connection, state["character_id"], payload, "使用")
    if quantity != 1:
        raise GameActionError(
            "VALIDATION_FAILED", "每次只能使用一件物品", 422,
            [{"field": "payload.quantity", "message": "必须为 1"}],
        )
    item_id = stack["item_id"]
    heal_hp = item_heal_hp(item_id)
    if heal_hp is None:
        if isinstance(ITEM_USE_RULES, dict) and item_id not in ITEM_USE_RULES:
            raise GameActionError("ACTION_NOT_ALLOWED", "该物品暂不可使用", 409)
        logging.getLogger(__name__).error("Invalid item use rule for %s", item_id)
        raise GameActionError("INTERNAL_ERROR", "物品使用配置异常，本次未消耗物品", 500)

    before = state["hp_current"]
    after = min(state["hp_maximum"], before + heal_hp)
    if after <= before:
        raise GameActionError("ACTION_NOT_ALLOWED", "生命值已满，无需使用该物品", 409)

    remaining = consume_stack(connection, state["character_id"], stack, quantity)
    connection.execute(
        """
        UPDATE game_states
        SET hp_current = ?, state_version = state_version + 1, updated_at = ?
        WHERE character_id = ?
        """,
        (after, utc_now(), state["character_id"]),
    )
    result = {
        "stack_id": stack["id"],
        "item_id": item_id,
        "quantity_used": quantity,
        "quantity_remaining": remaining,
        "stack_removed": remaining == 0,
        "hp_before": before,
        "hp_after": after,
        "hp_restored": after - before,
        "message": f"你使用了{ITEM_CATALOG[item_id]['name']} × {quantity}，恢复了 {after - before} 点生命值。",
    }
    if remaining > MAX_JS_SAFE_INTEGER:
        result["quantity_remaining_text"] = str(remaining)
    return result


def _validated_bank_rules() -> tuple[set[str], int | None]:
    if not isinstance(BANK_RULES, dict):
        logging.getLogger(__name__).error("Bank rules must be a mapping")
        raise GameActionError("INTERNAL_ERROR", "银行配置异常", 500)
    access_location_ids = BANK_RULES.get("access_location_ids")
    max_stacks = BANK_RULES.get("max_stacks")
    if (
        not isinstance(access_location_ids, (set, frozenset))
        or any(not isinstance(location_id, str) or not location_id for location_id in access_location_ids)
        or (max_stacks is not None and (type(max_stacks) is not int or max_stacks < 1))
    ):
        logging.getLogger(__name__).error("Bank rules are invalid")
        raise GameActionError("INTERNAL_ERROR", "银行配置异常", 500)
    return set(access_location_ids), max_stacks


def bank_is_accessible(location_id: str) -> bool:
    access_location_ids, max_stacks = _validated_bank_rules()
    return max_stacks is not None and location_id in access_location_ids


def _execute_bank_transfer(
    connection: sqlite3.Connection,
    state: sqlite3.Row,
    payload: dict,
    direction: str,
) -> dict:
    access_location_ids, max_stacks = _validated_bank_rules()
    if state["current_location_id"] not in access_location_ids:
        raise GameActionError("ACTION_NOT_ALLOWED", "当前地点无法访问银行", 409)
    if max_stacks is None:
        raise GameActionError("ACTION_NOT_ALLOWED", "银行容量尚未配置", 409)

    allowed_fields = {"stack_id", "quantity"}
    unknown_fields = sorted(set(payload) - allowed_fields)
    if unknown_fields:
        raise GameActionError(
            "VALIDATION_FAILED",
            "银行存取请求包含不支持的字段",
            422,
            [{"field": f"payload.{field}", "message": "字段不允许由客户端提交"} for field in unknown_fields],
        )

    stack_id = payload.get("stack_id")
    if not isinstance(stack_id, str) or not stack_id.strip() or len(stack_id) > 128:
        raise GameActionError(
            "VALIDATION_FAILED",
            "必须提供有效的物品堆叠 ID",
            422,
            [{"field": "payload.stack_id", "message": "必须是 1 到 128 字符的字符串"}],
        )
    quantity = payload.get("quantity")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
        raise GameActionError(
            "VALIDATION_FAILED",
            "存取数量必须是正整数",
            422,
            [{"field": "payload.quantity", "message": "必须是大于 0 的整数"}],
        )

    source_container = "inventory" if direction == "deposit" else "bank"
    destination_container = "bank" if direction == "deposit" else "inventory"
    stack = connection.execute(
        """
        SELECT id, item_id, quantity, metadata_json
        FROM inventory_stacks
        WHERE id = ? AND character_id = ? AND container_id = ?
        """,
        (stack_id, state["character_id"], source_container),
    ).fetchone()
    if stack is None:
        name = "背包" if source_container == "inventory" else "银行"
        raise GameActionError("CONTENT_NOT_FOUND", f"{name}物品堆叠不存在", 404)
    if quantity > stack["quantity"]:
        raise GameActionError("INSUFFICIENT_ITEMS", "物品数量不足", 422)
    require_unreserved(connection, stack, quantity)
    if direction == "deposit" and stack["item_id"] in BANK_RULES.get("blocked_item_ids", ()):
        raise GameActionError("ACTION_NOT_ALLOWED", "该物品不能存入银行", 409)

    destination = connection.execute(
        """
        SELECT id, quantity
        FROM inventory_stacks
        WHERE character_id = ? AND container_id = ?
          AND item_id = ? AND metadata_json = ?
        """,
        (state["character_id"], destination_container, stack["item_id"], stack["metadata_json"]),
    ).fetchone()
    destination_created = destination is None
    check_capacity(connection, state["character_id"], destination_container,
                   stack["item_id"], quantity, new_stack=destination_created)
    destination_quantity = quantity
    destination_stack_id = stack["id"]

    if destination is not None:
        destination_quantity += destination["quantity"]
        if destination_quantity > MAX_SQLITE_INTEGER:
            raise GameActionError("VALIDATION_FAILED", "物品堆叠数量超出可保存范围", 422)
        connection.execute(
            """
            UPDATE inventory_stacks
            SET quantity = ?, updated_at = ?
            WHERE id = ? AND character_id = ? AND container_id = ?
            """,
            (
                destination_quantity,
                utc_now(),
                destination["id"],
                state["character_id"],
                destination_container,
            ),
        )
        destination_stack_id = destination["id"]
    else:
        next_slot = connection.execute(
            """
            SELECT COALESCE(MAX(slot_index), -1) + 1
            FROM inventory_stacks
            WHERE character_id = ? AND container_id = ?
            """,
            (state["character_id"], destination_container),
        ).fetchone()[0]
        if quantity == stack["quantity"]:
            connection.execute(
                """
                UPDATE inventory_stacks
                SET container_id = ?, slot_index = ?, updated_at = ?
                WHERE id = ? AND character_id = ? AND container_id = ?
                """,
                (
                    destination_container,
                    next_slot,
                    utc_now(),
                    stack["id"],
                    state["character_id"],
                    source_container,
                ),
            )
        else:
            destination_stack_id = str(uuid.uuid4())
            now = utc_now()
            connection.execute(
                """
                INSERT INTO inventory_stacks
                (id, character_id, container_id, item_id, quantity, slot_index,
                 metadata_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    destination_stack_id,
                    state["character_id"],
                    destination_container,
                    stack["item_id"],
                    quantity,
                    next_slot,
                    stack["metadata_json"],
                    now,
                    now,
                ),
            )

    source_quantity = stack["quantity"] - quantity
    if source_quantity:
        connection.execute(
            """
            UPDATE inventory_stacks
            SET quantity = ?, updated_at = ?
            WHERE id = ? AND character_id = ? AND container_id = ?
            """,
            (source_quantity, utc_now(), stack["id"], state["character_id"], source_container),
        )
    elif destination is not None:
        connection.execute(
            """
            DELETE FROM inventory_stacks
            WHERE id = ? AND character_id = ? AND container_id = ?
            """,
            (stack["id"], state["character_id"], source_container),
        )

    connection.execute(
        """
        UPDATE game_states
        SET state_version = state_version + 1, updated_at = ?
        WHERE character_id = ?
        """,
        (utc_now(), state["character_id"]),
    )
    return {
        "direction": direction,
        "item_id": stack["item_id"],
        "source_stack_id": stack["id"],
        "destination_stack_id": destination_stack_id,
        "quantity_moved": quantity,
        "source_quantity_after": source_quantity,
        "destination_quantity_after": destination_quantity,
        "destination_stack_created": destination_created,
    }


def _travel_option(origin: str, destination_id: str, time_of_day: str) -> dict:
    """Use the same public terms for the route list and settlement."""
    destination = TRAVEL_LOCATIONS[destination_id]
    cost = TRAVEL_RULES.get("cost_copper")
    advance = TRAVEL_RULES.get("advance_time")
    if type(cost) is not int or not 0 <= cost <= MAX_SQLITE_INTEGER:
        raise GameActionError("INTERNAL_ERROR", "旅行费用配置异常", 500)
    if not isinstance(destination, dict) or time_of_day not in TIME_OF_DAY_NEXT:
        raise GameActionError("INTERNAL_ERROR", "旅行路线或时段配置异常", 500)
    minutes = destination.get("travel_minutes")
    level = destination.get("minimum_level")
    name = destination.get("name")
    region = destination.get("region", "")
    if (type(advance) is not bool or type(minutes) is not int or not 0 <= minutes <= MAX_JS_SAFE_INTEGER
            or type(level) is not int or not 1 <= level <= MAX_JS_SAFE_INTEGER
            or not isinstance(name, str) or not name.strip() or not isinstance(region, str)):
        raise GameActionError("INTERNAL_ERROR", "旅行路线配置异常", 500)
    via = TRAVEL_VIA.get((origin, destination_id), ())
    if (not isinstance(via, (tuple, list)) or any(not isinstance(p, str) or p not in TRAVEL_LOCATIONS for p in via)
            or len(set((origin, *via, destination_id))) != len(via) + 2):
        raise GameActionError("INTERNAL_ERROR", "中转路线配置异常", 500)
    for stop in via:
        minute_count = TRAVEL_LOCATIONS[stop]["travel_minutes"]
        required = TRAVEL_LOCATIONS[stop]["minimum_level"]
        if type(minute_count) is not int or minute_count < 0 or type(required) is not int or required < 1:
            raise GameActionError("INTERNAL_ERROR", "中转地点配置异常", 500)
        minutes += minute_count
        level = max(level, required)
    cost = 0 if destination_id == "camp" else cost * (len(via) + 1)
    if minutes > MAX_JS_SAFE_INTEGER or cost > MAX_SQLITE_INTEGER:
        raise GameActionError("INTERNAL_ERROR", "路线总计超出范围", 500)
    option = {
        "from_location_id": origin, "destination_id": destination_id,
        "destination_name": name, "region": region, "minimum_level": level,
        "via": [{"id": p, "name": TRAVEL_LOCATIONS[p]["name"]} for p in via],
        "free_return": destination_id == "camp" or "camp" in TRAVEL_ROUTES.get(destination_id, set()),
        "travel_minutes": minutes, "cost_copper": cost,
        "arrival_time_of_day": TIME_OF_DAY_NEXT[time_of_day] if advance else time_of_day,
    }
    option["travel_version"] = request_hash({**option, "departure_time_of_day": time_of_day})
    if cost > MAX_JS_SAFE_INTEGER:
        option["cost_copper_text"] = str(cost)
    return option


def _connected(origin, destination):
    path = (origin, *TRAVEL_VIA.get((origin, destination), ()), destination)
    return all(end in TRAVEL_ROUTES.get(start, set()) for start, end in zip(path, path[1:]))


def travel_options(origin: str, time_of_day: str) -> list[dict]:
    routes = TRAVEL_ROUTES.get(origin, set())
    return [
        _travel_option(origin, destination_id, time_of_day)
        for destination_id in TRAVEL_LOCATIONS
        if destination_id != origin and destination_id in routes and _connected(origin, destination_id)
    ]


def _execute_travel(connection: sqlite3.Connection, character, state: dict, payload: dict, event_id: str) -> dict:
    fields = ("destination_id", "travel_version") if "travel_version" in payload else ("destination_id",)
    validate_intent(payload, *fields)
    destination_id = payload["destination_id"]
    origin = state["current_location_id"]
    if destination_id not in TRAVEL_LOCATIONS:
        raise GameActionError("CONTENT_NOT_FOUND", "目的地不存在", 404)
    if destination_id == origin:
        raise GameActionError("ACTION_NOT_ALLOWED", "已经在该地点", 409)
    if destination_id not in TRAVEL_ROUTES.get(origin, set()) or not _connected(origin, destination_id):
        raise GameActionError("ACTION_NOT_ALLOWED", "当前地点没有通往该目的地的路线", 409)

    option = _travel_option(origin, destination_id, state["time_of_day"])
    if "travel_version" in payload and payload["travel_version"] != option["travel_version"]:
        raise GameActionError("TRAVEL_ROUTE_CHANGED", "旅行条件已变化，未扣款，请重新确认。", 409)
    if character["level"] < option["minimum_level"]:
        raise GameActionError("ACTION_NOT_ALLOWED", "角色等级不足，无法前往该地点", 409)

    cost = option["cost_copper"]
    if cost:
        apply_currency_delta(connection, character["id"], -cost, "travel.move", event_id)

    next_time = option["arrival_time_of_day"]
    connection.execute(
        """
        UPDATE game_states
        SET current_location_id = ?, time_of_day = ?, state_version = state_version + 1, updated_at = ?
        WHERE character_id = ?
        """,
        (destination_id, next_time, utc_now(), state["character_id"]),
    )
    return {
        "from_location_id": origin,
        "destination_id": destination_id,
        "destination_name": option["destination_name"],
        "travel_minutes": option["travel_minutes"],
        "cost_copper": cost,
        **({"cost_copper_text": str(cost)} if cost > MAX_JS_SAFE_INTEGER else {}),
        "time_of_day": next_time,
    }


def _pick_exploration_result(rule: dict, random_source=None) -> dict:
    results = rule["results"]
    total_weight = sum(item["weight"] for item in results)
    source = random_source or secrets.SystemRandom().random
    roll = source()
    if (
        isinstance(roll, bool)
        or not isinstance(roll, (int, float))
        or not math.isfinite(roll)
        or not 0 <= roll < 1
    ):
        raise ValueError("随机源必须返回 [0, 1) 范围内的数值")
    threshold = roll * total_weight
    for result in results:
        threshold -= result["weight"]
        if threshold < 0:
            return result
    return results[-1]


def _grant_exploration_item(
    connection: sqlite3.Connection, character_id: str, location_id: str, result_id: str, event_id: str,
    terms=None,
) -> dict | None:
    key = result_id if terms else (location_id, result_id)
    rewards = terms["items"] if terms else EXPLORATION_ITEM_REWARDS
    if key not in rewards:
        return None
    reward = rewards[key]
    if (
        not isinstance(reward, dict)
        or set(reward) != {"item_id", "quantity"}
        or not isinstance(reward["item_id"], str)
        or reward["item_id"] not in ITEM_CATALOG
        or type(reward["quantity"]) is not int
        or not 1 <= reward["quantity"] <= MAX_SQLITE_INTEGER
    ):
        logging.getLogger(__name__).error("Invalid exploration item reward for %s/%s", location_id, result_id)
        raise GameActionError("INTERNAL_ERROR", "探索奖励配置异常，本次探索未结算", 500)

    return deliver_loot(connection, character_id, event_id, reward["item_id"], reward["quantity"], solo=True)


def _grant_exploration_currency(
    connection: sqlite3.Connection, character_id: str, location_id: str, result_id: str, event_id: str,
    terms=None,
) -> dict | None:
    key = result_id if terms else (location_id, result_id)
    rewards = terms["currency"] if terms else EXPLORATION_CURRENCY_REWARDS
    if key not in rewards:
        return None
    reward = rewards[key]
    if (
        not isinstance(reward, dict)
        or set(reward) != {"delta_copper"}
        or type(reward["delta_copper"]) is not int
        or not 1 <= reward["delta_copper"] <= MAX_SQLITE_INTEGER
    ):
        logging.getLogger(__name__).error("Invalid exploration currency reward for %s/%s", location_id, result_id)
        raise GameActionError("INTERNAL_ERROR", "探索奖励配置异常，本次探索未结算", 500)

    delta_copper = reward["delta_copper"]
    try:
        balance_after = apply_currency_delta(
            connection,
            character_id,
            delta_copper,
            "exploration.reward",
            event_id,
        )
    except CurrencyError as error:
        raise GameActionError(error.code, error.message, error.status) from error

    display = {"delta_copper": delta_copper, "balance_after": balance_after}
    for field in ("delta_copper", "balance_after"):
        if display[field] > MAX_JS_SAFE_INTEGER:
            display[f"{field}_text"] = str(display[field])
    return display


def _execute_exploration(
    connection: sqlite3.Connection,
    character,
    state: dict,
    payload: dict,
    event_id: str,
    random_source=None,
    *, terms=None,
) -> dict:
    allowed_fields = {"location_id"}
    unknown_fields = sorted(set(payload) - allowed_fields)
    if unknown_fields:
        raise GameActionError(
            "VALIDATION_FAILED",
            "探索请求只能提交地点 ID",
            422,
            [{"field": f"payload.{field}", "message": "字段不允许由客户端提交"} for field in unknown_fields],
        )

    location_id = payload.get("location_id")
    if not isinstance(location_id, str) or not location_id:
        raise GameActionError(
            "VALIDATION_FAILED",
            "必须提供探索地点",
            422,
            [{"field": "payload.location_id", "message": "必须是非空字符串"}],
        )
    if not terms and location_id not in EXPLORATION_ALLOWED_LOCATION_IDS:
        raise GameActionError("CONTENT_NOT_FOUND", "探索地点不存在", 404)
    if location_id != state["current_location_id"]:
        raise GameActionError("ACTION_NOT_ALLOWED", "只能探索当前地点", 409)
    if state["hp_current"] <= 0:
        raise GameActionError("ACTION_NOT_ALLOWED", "生命值为零时不能探索", 409)

    rule = terms["rule"] if terms else EXPLORATION_RULES[location_id]
    result_definition = (rule["results"][0] if terms and terms.get("encounter")
                         else _pick_exploration_result(rule, random_source))
    item_reward = _grant_exploration_item(
        connection, character["id"], location_id, result_definition["id"], event_id, terms,
    )
    currency_reward = _grant_exploration_currency(
        connection, character["id"], location_id, result_definition["id"], event_id, terms,
    )
    experience = result_definition["experience"]
    updated_character = character
    if experience:
        updated_character = award_experience(
            connection,
            character["id"],
            experience,
            manage_transaction=False,
        )

    previous_maximum = state["hp_maximum"]
    updated_maximum = previous_maximum
    if isinstance(updated_character, dict):
        updated_maximum = int(updated_character["derived"]["hit_points"]["maximum"])
    maximum_gain = max(0, updated_maximum - previous_maximum)
    hp_before_damage = min(updated_maximum, state["hp_current"] + maximum_gain)
    conditions = tick_effects(connection, character["id"], "explore")
    damage = result_definition["damage"] + sum(effect["damage"] for effect in conditions)
    next_hp = max(0, hp_before_damage - damage)
    requested_injuries = result_definition["injuries"]
    next_injuries = min(MAX_INJURIES, state["injuries"] + requested_injuries)
    next_time = state["time_of_day"]
    if rule["advance_time"]:
        next_time = TIME_OF_DAY_NEXT.get(next_time, "day")

    connection.execute(
        """
        UPDATE game_states
        SET hp_current = ?, injuries = ?, time_of_day = ?,
            state_version = state_version + 1, updated_at = ?
        WHERE character_id = ?
        """,
        (next_hp, next_injuries, next_time, utc_now(), state["character_id"]),
    )
    updated_experience = character["experience_points"]
    if isinstance(updated_character, dict):
        updated_experience = updated_character["experience_points"]
    result = {
        "location_id": location_id,
        "result_id": result_definition["id"],
        "result_type": result_definition["type"],
        "message": result_definition["message"],
        "duration_minutes": rule["duration_minutes"],
        "experience_awarded": updated_experience - character["experience_points"],
        "hp_before": state["hp_current"],
        "hp_after": next_hp,
        "hp_lost": max(0, state["hp_current"] - next_hp),
        "damage_taken": min(damage, hp_before_damage),
        "hp_gained_from_level": max(0, hp_before_damage - state["hp_current"]),
        "hp_maximum_before": previous_maximum,
        "hp_maximum_after": updated_maximum,
        "injuries_before": state["injuries"],
        "injuries_after": next_injuries,
        "injuries_added": next_injuries - state["injuries"],
        "time_of_day": next_time,
    }
    if conditions:
        result["effect_ticks"] = conditions
        result["message"] += " " + "、".join(f"{e['name']}造成 {e['damage']} 点伤害" for e in conditions) + "。"
    if result_definition.get("effect_id"):
        effect = apply_condition(connection, character["id"], result_definition["effect_id"], event_id)
        result["condition"] = effect
        result["message"] += f" 受到{effect['name']}影响，持续 {effect['remaining']} 轮。"
    if item_reward is not None:
        result["item_reward"] = item_reward
        result["message"] += " " + loot_text(item_reward)
    if currency_reward is not None:
        result["currency_reward"] = currency_reward
        amount_text = currency_reward.get("delta_copper_text", str(currency_reward["delta_copper"]))
        result["message"] += f" 获得铜币 × {amount_text}。"
    if terms and "step" in terms:
        site = record_site(connection, character["id"], terms, event_id)
        result["site_progress"] = site
        result["message"] += f" {site['name']} {site['before']}% → {site['after']}%。"
        if site["unlocked"]:
            result["message"] += " 解锁" + "、".join(site["unlocked"]) + "。"
    progress = record_exploration(connection, character["id"], location_id, event_id)
    if progress:
        result["quest_progress"] = progress
        for update in progress:
            status = "已完成，可领取奖励" if update["completed"] else f"探索进度 {update['progress']}/{update['required']}"
            result["message"] += f" 「{update['title']}」{status}。"
    party_progress = record_party_exploration(connection, character["id"], location_id, event_id)
    if party_progress:
        result["party_quest_progress"] = party_progress
        for update in party_progress:
            status = "已完成，可领取个人奖励" if update["completed"] else f"队伍探索进度 {update['progress']}/{update['required']}"
            result["message"] += f" 「{update['title']}」{status}。"
    return result


def _write_action_log(
    connection: sqlite3.Connection, character_id: str, state: sqlite3.Row, action: str, result: dict, event_id: str,
) -> sqlite3.Row:
    messages = {
        "tactic.set": "战术倾向已调整。",
        "rest.start": "你完成了休息，状态已经恢复。",
        "inventory.sort": "你整理了背包中的物品顺序。",
        "bank.deposit": "你把物品存入了银行。",
        "bank.withdraw": "你从银行取出了物品。",
    }
    if action == "travel.move":
        messages[action] = f"你抵达了{result['destination_name']}。"
    elif action == "inventory.move":
        messages[action] = messages["bank." + result["direction"]]
    elif "message" in result:
        messages[action] = result["message"]
    connection.execute(
        """
        INSERT INTO game_logs
        (character_id, event_id, event_type, message, detail_json, location_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            character_id,
            event_id,
            "combat" if action.startswith("battle.") or result.get("battle_id") else "system",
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
    random_source=None,
    clock=None,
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
            response = json.loads(existing["response_json"])
            connection.commit()
            return response

        state = state_with_hp_maximum(character, ensure_game_state(connection, character))
        if expected_version != state["state_version"]:
            raise GameActionError("STATE_VERSION_CONFLICT", "角色状态已变化，请重新读取状态", 409)
        if state.get("active_battle_id") is not None and action not in TURN_ACTIONS:
            raise GameActionError("BATTLE_IN_PROGRESS", "战斗尚未结束，请先在战术页完成战斗。", 409)
        if (state.get("active_run_id") and not state.get("active_battle_id")
                and action not in ("adventure.resolve", "adventure.stop")):
            raise GameActionError("ADVENTURE_IN_PROGRESS", "行动中只能查看状态或停止行动", 409)
        # One settlement ID links the action log to any inventory grant.
        event_id = str(uuid.uuid4())
        if action == "adventure.start":
            result = start_run(connection, character, state, action_payload, server_now_ms(clock))
        elif action in ("adventure.resolve", "adventure.stop"):
            result = advance_run(connection, character, state, action, action_payload, event_id,
                                 random_source, server_now_ms(clock), _execute_exploration)
        elif action in ("exploration.start", "income.start"):
            result = start_legacy(connection, character, state, action, action_payload, event_id, random_source,
                                  server_now_ms(clock), _execute_exploration)
        elif action == "battle.start" or action in TURN_ACTIONS:
            def finish_encounter(outcome):
                settle_battle_run(connection, character, state, outcome, event_id, server_now_ms(clock),
                                  _execute_exploration)

            result = execute_battle(connection, character, state, action, action_payload, event_id, random_source,
                                    on_end=finish_encounter)
        elif action == "tactic.set":
            result = _execute_tactic_set(connection, state, action_payload)
        elif action == "inventory.sort":
            result = _execute_inventory_sort(connection, state, action_payload)
        elif action == "inventory.drop":
            result = _execute_inventory_drop(connection, state, action_payload)
        elif action == "inventory.use":
            result = _execute_inventory_use(connection, state, action_payload)
        elif action in ("equipment.equip", "equipment.unequip"):
            result = change_equipment(connection, character, state, action, action_payload)
        elif action in CATALOGS or action == "currency.exchange":
            result = execute_economy(connection, character, state, action, action_payload, event_id, random_source)
        elif action == "inventory.move":
            validate_intent(action_payload, "stack_id", "container_id", quantity=True)
            target = action_payload["container_id"]
            if target not in ("inventory", "bank"):
                raise GameActionError("VALIDATION_FAILED", "不支持该目标容器", 422)
            selection = {key: action_payload[key] for key in ("stack_id", "quantity")}
            direction = "deposit" if target == "bank" else "withdraw"
            result = _execute_bank_transfer(connection, state, selection, direction)
        elif action == "bank.deposit":
            result = _execute_bank_transfer(connection, state, action_payload, "deposit")
        elif action == "bank.withdraw":
            result = _execute_bank_transfer(connection, state, action_payload, "withdraw")
        elif action == "rest.start":
            result = execute_rest(connection, character, state, action_payload, event_id)
        elif action == "recovery.aid":
            result = first_aid(connection, character, state, action_payload)
        elif action == "recovery.return":
            if (action_payload or state["current_location_id"] == "camp"
                    or (state["hp_current"] > 0 and state["injuries"] < MAX_INJURIES)):
                raise GameActionError("ACTION_NOT_ALLOWED", "仅倒地或满伤势时可请求紧急护送", 409)
            connection.execute("""
                UPDATE game_states SET current_location_id='camp', state_version=state_version+1, updated_at=?
                WHERE character_id=?
            """, (utc_now(), character_id))
            result = {"message": "巡路人已免费将你护送到营地，请在休息页恢复。"}
        elif action == "travel.move":
            result = _execute_travel(connection, character, state, action_payload, event_id)
        elif action in ("quest.accept", "quest.claim"):
            result = execute_quest(connection, character, state, action, action_payload, event_id)
        elif action == "party.quest.claim":
            validate_intent(action_payload, "party_quest_id")
            result = claim_party_quest(connection, character_id, action_payload["party_quest_id"], event_id, utc_now())
            connection.execute("""
                UPDATE game_states SET state_version = state_version + 1, updated_at = ?
                WHERE character_id = ?
            """, (utc_now(), character_id))
        elif action in ("mail.read", "mail.claim"):
            result = execute_mail(connection, character_id, action, action_payload, event_id)
        elif action == "reward.claim":
            result = claim_loot(connection, character_id, action_payload, event_id)
        else:
            raise GameActionError("ACTION_NOT_ALLOWED", "当前动作尚未开放", 409)
        updated_state = connection.execute(
            "SELECT * FROM game_states WHERE character_id = ?",
            (character_id,),
        ).fetchone()
        log = _write_action_log(connection, character_id, updated_state, action, result, event_id)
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
    except (InventoryError, CurrencyError) as error:
        connection.rollback()
        raise GameActionError(error.code, error.message, error.status) from error
    except Exception:
        connection.rollback()
        raise
