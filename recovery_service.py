"""Rest quotes, resource expenditure and one-shot automatic recovery."""

import hashlib
import json
import math

try:
    from .currency_service import apply_currency_delta
    from .db import utc_now
    from .game_catalog import (CONDITION_RULES, ITEM_CATALOG, MAX_INJURIES, RESOURCE_RULES, REST_ALLOWED_LOCATION_IDS,
                               REST_RULES, TIME_OF_DAY_NEXT, TRAVEL_ROUTES)
    from .game_errors import GameActionError
    from .inventory_service import consume_stack
except ImportError:
    from currency_service import apply_currency_delta
    from db import utc_now
    from game_catalog import (CONDITION_RULES, ITEM_CATALOG, MAX_INJURIES, RESOURCE_RULES, REST_ALLOWED_LOCATION_IDS,
                              REST_RULES, TIME_OF_DAY_NEXT, TRAVEL_ROUTES)
    from game_errors import GameActionError
    from inventory_service import consume_stack


def resources(connection, character):
    spent = dict(connection.execute("SELECT resource_id, spent FROM character_resources WHERE character_id = ?",
                                    (character["id"],)).fetchall())
    return [{"resource_id": key, **rule, "remaining": max(0, rule["maximum"] - spent.get(key, 0))}
            for key, rule in RESOURCE_RULES.items()]


def spend_resource(connection, character, key):
    resource = next((r for r in resources(connection, character) if r["resource_id"] == key), None)
    if not resource or resource["remaining"] <= 0:
        raise GameActionError("RESOURCE_EXHAUSTED", "该资源已用尽，请先休息", 409)
    connection.execute("""
        INSERT INTO character_resources(character_id, resource_id, spent, updated_at) VALUES (?, ?, 1, ?)
        ON CONFLICT(character_id, resource_id) DO UPDATE SET spent = spent + 1, updated_at = excluded.updated_at
    """, (character["id"], key, utc_now()))
    return resource["remaining"] - 1


def effects(connection, cid):
    return [dict(row) for row in connection.execute("""
        SELECT effect_id, name, category, tick_on, remaining, damage, source_id
        FROM active_effects WHERE character_id = ? ORDER BY effect_id
    """, (cid,))]


def apply_condition(connection, cid, effect_id, source_id):
    rule = CONDITION_RULES[effect_id]
    connection.execute("""
        INSERT INTO active_effects(character_id, effect_id, source_id, name, category, tick_on, remaining, damage)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(character_id, effect_id) DO UPDATE SET
            remaining = MAX(remaining, excluded.remaining), source_id = excluded.source_id
    """, (cid, effect_id, source_id, rule["name"], rule["category"], rule["tick_on"],
          rule["remaining"], rule["damage"]))
    return {"effect_id": effect_id, **rule}


def tick_effects(connection, cid, boundary):
    changes = [r for r in effects(connection, cid) if r["tick_on"] == boundary]
    if changes:
        connection.execute("DELETE FROM active_effects WHERE character_id = ? AND tick_on = ? AND remaining = 1",
                           (cid, boundary))
        connection.execute("UPDATE active_effects SET remaining = remaining - 1 WHERE character_id = ? AND tick_on = ?",
                           (cid, boundary))
    return changes


def rest_quote(connection, character, state, kind):
    rule = REST_RULES[kind]
    cid = character["id"]
    maximum, current = state["hp_maximum"], state["hp_current"]
    amount = max(rule["heal_minimum"], math.ceil(maximum * rule["heal_fraction"]))
    refresh = [r for r in resources(connection, character)
               if r["refresh"] == kind and r["remaining"] < r["maximum"]]
    due = [r for r in effects(connection, cid) if r["tick_on"] == kind]
    hp_after = max(0, min(maximum, current + amount) - sum(r["damage"] for r in due))
    injuries = max(0, state["injuries"] - rule["reduce_injuries"])
    cost = rule.get("cost_copper", 0)
    supply = rule.get("supply_id")
    if type(cost) is not int or not 0 <= cost < 2**53 or (supply is not None and supply not in ITEM_CATALOG):
        raise GameActionError("INTERNAL_ERROR", "休息配置异常", 500)
    reason = ""
    if state["current_location_id"] not in REST_ALLOWED_LOCATION_IDS:
        reason = "请先回营休息"
    elif hp_after == current and injuries == state["injuries"] and not refresh and not due:
        reason = "当前没有需要恢复的项目"
    elif cost:
        wallet = connection.execute("SELECT copper_total FROM character_wallets WHERE character_id = ?", (cid,)).fetchone()
        if not wallet or wallet[0] < cost:
            reason = "铜币不足"
    if not reason and supply and not _supply(connection, cid, supply):
        reason = "缺少" + ITEM_CATALOG[supply]["name"]
    quote = {
        "kind": kind, "hp_before": current, "hp_after": hp_after, "hp_restored": hp_after - current,
        "injuries_before": state["injuries"], "injuries_after": injuries,
        "time_of_day": TIME_OF_DAY_NEXT[state["time_of_day"]] if rule["advance_time"] else state["time_of_day"],
        "refresh": refresh, "effects": due, "cost_copper": cost, "supply_id": supply,
        "supply_name": ITEM_CATALOG[supply]["name"] if supply else None,
        "available": not reason, "reason": reason,
    }
    quote["rest_version"] = hashlib.sha256(json.dumps(quote, sort_keys=True).encode()).hexdigest()
    return quote


def _supply(connection, cid, item_id):
    return connection.execute("""
        SELECT s.id, s.quantity FROM inventory_stacks s
        LEFT JOIN character_equipment e ON e.inventory_stack_id = s.id
        WHERE s.character_id = ? AND s.container_id='inventory' AND s.item_id = ?
            AND s.quantity > (e.slot_id IS NOT NULL)
        ORDER BY s.slot_index, s.id LIMIT 1
    """, (cid, item_id)).fetchone()


def recovery_view(connection, character, state):
    return {"resources": resources(connection, character), "effects": effects(connection, character["id"]),
            "max_injuries": MAX_INJURIES,
            "rest": [rest_quote(connection, character, state, kind) for kind in ("short", "long")]}


def execute_rest(connection, character, state, payload, event_id, *, automatic=False):
    kind = payload.get("kind")
    if (not isinstance(kind, str) or kind not in REST_RULES or set(payload) - {"kind", "location_id", "rest_version"}
            or ("rest_version" in payload and not isinstance(payload["rest_version"], str))):
        raise GameActionError("VALIDATION_FAILED", "休息类型或参数无效", 422)
    if payload.get("location_id", state["current_location_id"]) != state["current_location_id"]:
        raise GameActionError("ACTION_NOT_ALLOWED", "只能在当前地点休息", 409)
    quote = rest_quote(connection, character, state, kind)
    cost, supply = quote["cost_copper"], quote["supply_id"]
    if (payload.get("rest_version", quote["rest_version"]) != quote["rest_version"]
            or ((cost or supply) and (automatic or "rest_version" not in payload))):
        raise GameActionError("REST_CHANGED", "休息条款有变化，请重新确认", 409)
    if not quote["available"]:
        raise GameActionError("ACTION_NOT_ALLOWED", quote["reason"], 409)
    cid = character["id"]
    if cost:
        apply_currency_delta(connection, cid, -cost, "rest.start", event_id)
    if supply:
        consume_stack(connection, cid, _supply(connection, cid, supply), 1)
    for resource in quote["refresh"]:
        connection.execute("DELETE FROM character_resources WHERE character_id = ? AND resource_id = ?",
                           (cid, resource["resource_id"]))
    tick_effects(connection, cid, kind)
    connection.execute("""
        UPDATE game_states SET hp_current = ?, injuries = ?, time_of_day = ?,
            state_version = state_version + ?, updated_at = ? WHERE character_id = ?
    """, (quote["hp_after"], quote["injuries_after"], quote["time_of_day"], int(not automatic), utc_now(), cid))
    label = "短休" if kind == "short" else "长休"
    quote["message"] = f"{label}完成，生命 {quote['hp_before']} → {quote['hp_after']}，伤势 {quote['injuries_after']}。"
    return quote


def first_aid(connection, character, state, payload):
    if payload:
        raise GameActionError("VALIDATION_FAILED", "野外急救不接受额外参数", 422)
    if state["hp_current"] <= 0 or state["hp_current"] >= state["hp_maximum"]:
        raise GameActionError("ACTION_NOT_ALLOWED", "倒地或生命已满时不能急救", 409)
    remaining = spend_resource(connection, character, "field-aid")
    after = min(state["hp_maximum"], state["hp_current"] + 2)
    connection.execute("""
        UPDATE game_states SET hp_current = ?, state_version = state_version + 1, updated_at = ? WHERE character_id = ?
    """, (after, utc_now(), character["id"]))
    return {"hp_after": after, "remaining": remaining, "message": f"使用野外急救，生命恢复至 {after}。"}


def recovery_policy(payload):
    policy = payload.get("recovery", {})
    if not isinstance(policy, dict) or set(policy) - {"below_percent", "auto_rest"}:
        raise GameActionError("VALIDATION_FAILED", "自动休整设置无效", 422)
    threshold, auto = policy.get("below_percent", 0), policy.get("auto_rest", False)
    if type(threshold) is not int or not 0 <= threshold <= 100 or type(auto) is not bool:
        raise GameActionError("VALIDATION_FAILED", "生命阈值须为 0～100，自动休整须为开关", 422)
    return {"below_percent": threshold, "auto_rest": auto}


def below(hp, maximum, threshold):
    return hp * 100 < maximum * threshold


def auto_recover(connection, cid, event_id):
    """The run is closed first. At most one free camp rest, no unattended spending or re-entry."""
    state = dict(connection.execute("SELECT * FROM game_states WHERE character_id=?", (cid,)).fetchone())
    here = state["current_location_id"]
    if here != "camp" and "camp" not in TRAVEL_ROUTES.get(here, ()):
        return {"message": "没有可用的回营路线，已停止自动休整。"}
    character = connection.execute("SELECT * FROM characters WHERE id=?", (cid,)).fetchone()
    state["hp_maximum"] = json.loads(character["derived_stats_json"])["hit_points"]["maximum"]
    state["current_location_id"] = "camp"
    if here != "camp":
        state["time_of_day"] = TIME_OF_DAY_NEXT[state["time_of_day"]]
    kind = "long" if state["injuries"] else "short"
    quote = rest_quote(connection, character, state, kind)
    if quote["cost_copper"] or quote["supply_id"] or not quote["available"]:
        return {"message": "休整需要额外消耗或没有可恢复项目，已停止，未扣费。"}
    connection.execute("UPDATE game_states SET current_location_id='camp' WHERE character_id=?", (cid,))
    result = execute_rest(connection, character, state, {"kind": kind}, event_id, automatic=True)
    result["message"] = "已在营地自动休整一次。" + result["message"]
    return result
