"""Server-owned price, crafting and skill checks inside the game action transaction."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import secrets
import sqlite3

try:
    from .config import CATALOG
    from .currency_service import (
        MAX_SQLITE_INTEGER, apply_currency_delta, coin_counts, exchange_currency, exchange_rates, exchange_version,
    )
    from .db import utc_now
    from .game_catalog import (
        CRAFT_RECIPES, INCOME_ACTIVITIES, INITIAL_ASSETS, ITEM_CATALOG, SHOP_OFFERS,
        TIME_OF_DAY_NEXT, TRAVEL_LOCATIONS,
    )
    from .game_errors import GameActionError, validate_intent
    from .inventory_service import consume_stack, grant_inventory_item
except ImportError:
    from config import CATALOG
    from currency_service import (
        MAX_SQLITE_INTEGER, apply_currency_delta, coin_counts, exchange_currency, exchange_rates, exchange_version,
    )
    from db import utc_now
    from game_catalog import (
        CRAFT_RECIPES, INCOME_ACTIVITIES, INITIAL_ASSETS, ITEM_CATALOG, SHOP_OFFERS,
        TIME_OF_DAY_NEXT, TRAVEL_LOCATIONS,
    )
    from game_errors import GameActionError, validate_intent
    from inventory_service import consume_stack, grant_inventory_item


MAX_JS_INTEGER = 2**53 - 1
CATALOGS = {
    "shop.buy": ("offer_id", "offer_version", SHOP_OFFERS),
    "craft.start": ("recipe_id", "recipe_version", CRAFT_RECIPES),
    "income.start": ("activity_id", "activity_version", INCOME_ACTIVITIES),
}


def _valid_amount(value, minimum=1):
    return type(value) is int and minimum <= value <= MAX_SQLITE_INTEGER


def _valid_items(items):
    return isinstance(items, dict) and all(
        item in ITEM_CATALOG and _valid_amount(quantity) for item, quantity in items.items()
    )


def _initial_event_id(character_id):
    return f"initial:{character_id}"


def grant_initial_assets(connection, character_id):
    """Called only when the first authoritative game state is inserted."""
    if (not isinstance(INITIAL_ASSETS, dict) or set(INITIAL_ASSETS) - {"copper", "items"}
            or not _valid_amount(INITIAL_ASSETS.get("copper", 0), 0)
            or not _valid_items(INITIAL_ASSETS.get("items", {}))):
        raise GameActionError("INTERNAL_ERROR", "初始资产配置异常", 500)
    event = _initial_event_id(character_id)
    if INITIAL_ASSETS.get("copper"):
        apply_currency_delta(connection, character_id, INITIAL_ASSETS["copper"], "initial.assets", event)
    for index, (item_id, count) in enumerate(sorted(INITIAL_ASSETS.get("items", {}).items())):
        grant_inventory_item(connection, character_id, item_id, count, f"{event}:{index}")


def initial_asset_receipt(connection, character_id):
    """Reconstruct the original grants, independent of current holdings and rules."""
    event = _initial_event_id(character_id)
    credit = connection.execute("""
        SELECT delta_copper FROM currency_ledger
        WHERE character_id = ? AND action_event_id = ? AND reason_code = 'initial.assets'
    """, (character_id, event)).fetchone()
    prefix = event + ":"
    # The prefix already contains the character UUID. Favor its primary-key
    # range over scanning every grant this character has ever received.
    rows = connection.execute("""
        SELECT action_event_id, item_id, quantity FROM inventory_grant_events
        WHERE action_event_id GLOB ? AND likely(character_id = ?)
        ORDER BY item_id
    """, (prefix + "[0-9]*", character_id))
    items = []
    for row in rows:
        # Only the numbered grants issued by grant_initial_assets belong here.
        if not row["action_event_id"].removeprefix(prefix).isdecimal():
            continue
        item_id = row["item_id"]
        items.append(_with_exact_text({
            "item_id": item_id, "name": ITEM_CATALOG.get(item_id, {}).get("name", item_id),
            "quantity": row["quantity"],
        }))
    if not credit and not items:
        return None
    return _with_exact_text({"copper": credit["delta_copper"] if credit else 0, "items": items})


def _valid_rule(action, rule):
    if not isinstance(rule, dict):
        return False
    locations = rule.get("location_ids")
    classes = rule.get("class_ids", set())
    if (not isinstance(locations, (set, frozenset)) or not locations or not locations <= TRAVEL_LOCATIONS.keys()
            or not isinstance(classes, (set, frozenset)) or not classes <= CATALOG["classes"].keys()
            or not _valid_amount(rule.get("minimum_level", 1))):
        return False
    allowed = {"location_ids", "class_ids", "minimum_level"}
    if action == "shop.buy":
        allowed |= {"item_id", "price_copper", "discount_copper", "stock", "limit_per_character"}
        return (
            rule.keys() <= allowed and isinstance(rule.get("item_id"), str) and rule["item_id"] in ITEM_CATALOG
            and _valid_amount(rule.get("price_copper")) and _valid_amount(rule.get("discount_copper", 0), 0)
            and rule.get("discount_copper", 0) < rule["price_copper"]
            and _valid_amount(rule.get("stock"), 0) and _valid_amount(rule.get("limit_per_character"))
        )
    if type(rule.get("advance_time")) is not bool:
        return False
    allowed.add("advance_time")
    if action == "craft.start":
        allowed |= {"ingredients", "output_id", "output_quantity", "cost_copper"}
        return (
            rule.keys() <= allowed and bool(rule.get("ingredients")) and _valid_items(rule["ingredients"])
            and isinstance(rule.get("output_id"), str) and rule["output_id"] in ITEM_CATALOG
            and _valid_amount(rule.get("output_quantity")) and _valid_amount(rule.get("cost_copper"), 0)
        )
    allowed |= {"name", "skill_id", "dc", "reward_copper", "duration_seconds"}
    return (
        rule.keys() <= allowed and isinstance(rule.get("name"), str) and bool(rule["name"].strip())
        and isinstance(rule.get("skill_id"), str) and rule["skill_id"] in CATALOG["skills"]
        and _valid_amount(rule.get("dc")) and _valid_amount(rule.get("reward_copper"))
        and type(rule.get("duration_seconds", 0)) is int and 0 <= rule.get("duration_seconds", 0) <= 86400
    )


def _eligible(rule, character, location):
    return (location in rule["location_ids"] and character["level"] >= rule.get("minimum_level", 1)
            and (not rule.get("class_ids") or character["class_id"] in rule["class_ids"]))


def _remaining(connection, character_id, offer_id, rule):
    row = connection.execute("""
        SELECT COALESCE(SUM(quantity), 0) AS sold,
               COALESCE(SUM(CASE WHEN character_id = ? THEN quantity ELSE 0 END), 0) AS purchased
        FROM shop_purchases WHERE offer_id = ?
    """, (character_id, offer_id)).fetchone()
    return max(0, min(rule["stock"] - row["sold"], rule["limit_per_character"] - row["purchased"]))


def _unit_price(rule):
    return rule["price_copper"] - rule.get("discount_copper", 0)


def _terms_version(terms):
    return hashlib.sha256(json.dumps(terms, separators=(",", ":")).encode()).hexdigest()


def _offer_version(offer_id, rule):
    # Track what the buyer confirms. Stock is rechecked separately at checkout.
    item_id = rule["item_id"]
    terms = [offer_id, item_id, ITEM_CATALOG[item_id]["name"], _unit_price(rule)]
    return _terms_version(terms)


def _recipe_version(recipe_id, rule):
    # Eligibility is checked separately against the character at settlement.
    output = rule["output_id"]
    ingredients = [(item, ITEM_CATALOG[item]["name"], count)
                   for item, count in sorted(rule["ingredients"].items())]
    terms = [recipe_id, ingredients, output, ITEM_CATALOG[output]["name"],
             rule["output_quantity"], rule["cost_copper"], rule["advance_time"]]
    return _terms_version(terms)


def _skill_bonuses(character):
    skills = json.loads(character["derived_stats_json"]).get("skills")
    if not isinstance(skills, dict):
        return {}
    return {skill: bonus for skill, bonus in skills.items() if type(bonus) is int}


def _activity_version(activity_id, rule, bonus):
    skill = rule["skill_id"]
    terms = [activity_id, rule["name"], skill, CATALOG["skill_names"][skill], bonus,
             rule["dc"], rule["reward_copper"], rule["advance_time"], rule.get("duration_seconds", 0)]
    return _terms_version(terms)


def _with_exact_text(result):
    for key, value in list(result.items()):
        if type(value) is int and abs(value) > MAX_JS_INTEGER:
            result[key + "_text"] = str(value)
    return result


def economy_services(connection, character, location):
    """Show where to go without exposing the prices or terms of ineligible offers."""
    services = {}
    skills = _skill_bonuses(character)
    for action, feature in (("shop.buy", "shop"), ("craft.start", "workshop"), ("income.start", "income")):
        definitions = CATALOGS[action][2]
        valid = [(key, rule) for key, rule in definitions.items() if _valid_rule(action, rule)]
        local = [(key, rule) for key, rule in valid if location in rule["location_ids"]]
        eligible = [(key, rule) for key, rule in local if _eligible(rule, character, location)
                    and (action != "income.start" or rule["skill_id"] in skills)]
        if not valid:
            status = "error" if definitions else "closed"
        elif not local:
            status = "elsewhere"
        elif not eligible:
            status = "locked"
        elif action == "shop.buy" and not any(_remaining(connection, character["id"], key, rule)
                                               for key, rule in eligible):
            status = "sold_out"
        else:
            status = "open"
        services[feature] = {
            "status": status,
            "locations": sorted({place for _, rule in valid for place in rule["location_ids"]}),
        }
        if status == "locked":
            services[feature]["minimum_level"] = min(rule.get("minimum_level", 1) for _, rule in local)
    return services


def _ingredient_counts(connection, character_id):
    """Count exactly, without SQLite SUM overflow or a query per recipe."""
    counts = {}
    rows = connection.execute("""
        SELECT s.item_id, s.quantity, s.container_id, e.slot_id
        FROM inventory_stacks s LEFT JOIN character_equipment e ON e.inventory_stack_id = s.id
        WHERE s.character_id = ? AND s.container_id IN ('inventory', 'bank')
    """, (character_id,))
    for row in rows:
        item = counts.setdefault(row["item_id"], {"available": 0, "reserved": 0, "bank": 0})
        if row["container_id"] == "bank":
            item["bank"] += row["quantity"]
        else:
            reserved = int(row["slot_id"] is not None)
            item["available"] += row["quantity"] - reserved
            item["reserved"] += reserved
    return counts


def _ingredient(item, quantity, counts, character, location):
    values = counts.get(item, {"available": 0, "reserved": 0, "bank": 0})
    sources = []
    if values["bank"]:
        sources.append({"feature": "bank", "label": "从银行取回"})
    if any(_valid_rule("shop.buy", offer) and _eligible(offer, character, location)
           and offer["item_id"] == item for offer in SHOP_OFFERS.values()):
        sources.append({"feature": "shop", "label": "到店铺购买"})
    if any(_valid_rule("craft.start", recipe) and _eligible(recipe, character, location)
           and recipe["output_id"] == item for recipe in CRAFT_RECIPES.values()):
        sources.append({"feature": "workshop", "label": "在工坊制作" + ITEM_CATALOG[item]["name"]})
    if item == "blue-reed":
        sources.append({"feature": "explore" if location == "river" else "travel", "label": "前往河谷采芦"})
    return _with_exact_text({"item_id": item, "name": ITEM_CATALOG[item]["name"],
                             "quantity": quantity, **values, "sources": sources})

def economy_catalog(connection, character, location):
    """Expose only available choices, never the internal rule dictionaries."""
    rates = exchange_rates()
    result = {"offers": [], "recipes": [], "activities": [], "rates": rates}
    if rates:
        # A rate change can alter the split without changing the character version.
        # Read the coins under the quoted rates without initializing a wallet.
        wallet = connection.execute(
            "SELECT copper_total FROM character_wallets WHERE character_id = ?", (character["id"],)
        ).fetchone()
        total = wallet["copper_total"] if wallet else 0
        coins = coin_counts(connection, character["id"], total, rates=rates)
        result["exchange_version"] = exchange_version(rates)
        result["exchange_wallet"] = _with_exact_text({"copper_total": total, **coins})
    skills = _skill_bonuses(character) if INCOME_ACTIVITIES else {}
    counts = _ingredient_counts(connection, character["id"]) if CRAFT_RECIPES else {}
    for action, (_, _, definitions) in CATALOGS.items():
        for key, rule in definitions.items():
            if not _valid_rule(action, rule) or not _eligible(rule, character, location):
                continue
            if action == "shop.buy":
                result["offers"].append(_with_exact_text({
                    "id": key, "name": ITEM_CATALOG[rule["item_id"]]["name"], "price_copper": _unit_price(rule),
                    "offer_version": _offer_version(key, rule),
                    "remaining": _remaining(connection, character["id"], key, rule),
                }))
            elif action == "craft.start":
                result["recipes"].append(_with_exact_text({
                    "id": key, "name": ITEM_CATALOG[rule["output_id"]]["name"],
                    "recipe_version": _recipe_version(key, rule),
                    "quantity": rule["output_quantity"], "cost_copper": rule["cost_copper"],
                    "ingredients": [_ingredient(item, count, counts, character, location)
                                    for item, count in sorted(rule["ingredients"].items())],
                    "advance_time": rule["advance_time"],
                }))
            else:
                bonus = skills.get(rule["skill_id"])
                if bonus is None:
                    continue
                # Count passing d20 faces without consuming a roll or exposing the DC.
                successes = sum(die + bonus >= rule["dc"] for die in range(1, 21))
                result["activities"].append(_with_exact_text({
                    "id": key, "name": rule["name"], "skill": CATALOG["skill_names"][rule["skill_id"]],
                    "activity_version": _activity_version(key, rule, bonus),
                    "duration_seconds": rule.get("duration_seconds", 0),
                    "success_percent": successes * 5,
                    "reward_copper": rule["reward_copper"], "advance_time": rule["advance_time"],
                }))
    return result


def _buy(connection, character_id, offer_id, rule, quantity, event_id):
    if quantity > _remaining(connection, character_id, offer_id, rule):
        raise GameActionError("ACTION_NOT_ALLOWED", "库存不足或超出角色限购数量", 409)
    price = _unit_price(rule)
    cost = price * quantity
    if cost > MAX_SQLITE_INTEGER:
        raise GameActionError("VALIDATION_FAILED", "购买金额超出可保存范围", 422)
    balance = apply_currency_delta(connection, character_id, -cost, "shop.buy", event_id)
    item = rule["item_id"]
    grant = grant_inventory_item(connection, character_id, item, quantity, event_id)
    connection.execute("""
        INSERT INTO shop_purchases (action_event_id, offer_id, character_id, quantity, created_at)
        VALUES (?, ?, ?, ?, ?)
    """, (event_id, offer_id, character_id, quantity, utc_now()))
    return {
        "offer_id": offer_id, "item": _with_exact_text(grant), "unit_price_copper": price,
        "cost_copper": cost, "balance_after": balance,
        "message": f"你花费 {cost} 铜币购买了{ITEM_CATALOG[item]['name']} × {quantity}。",
    }


def _craft(connection, character_id, recipe_id, rule, event_id):
    selections = []
    for item_id, needed in rule["ingredients"].items():
        rows = connection.execute("""
            SELECT s.id, s.quantity, e.slot_id FROM inventory_stacks AS s
            LEFT JOIN character_equipment AS e ON e.inventory_stack_id = s.id
            WHERE s.character_id = ? AND s.container_id = 'inventory' AND s.item_id = ?
            ORDER BY s.slot_index, s.id
        """, (character_id, item_id))
        for stack in rows:
            available = stack["quantity"] - int(stack["slot_id"] is not None)
            used = min(available, needed)
            if used:
                selections.append((item_id, stack, used))
                needed -= used
            if not needed:
                break
        if needed:
            raise GameActionError("INSUFFICIENT_ITEMS", "背包中的可用材料不足", 422)

    cost = rule["cost_copper"]
    result = {"recipe_id": recipe_id, "cost_copper": cost, "consumed": []}
    if cost:
        result["balance_after"] = apply_currency_delta(connection, character_id, -cost, "craft.start", event_id)
    for item_id, stack, used in selections:
        consume_stack(connection, character_id, stack, used)
        result["consumed"].append(_with_exact_text({"item_id": item_id, "stack_id": stack["id"], "quantity": used}))
    output, quantity = rule["output_id"], rule["output_quantity"]
    result["item"] = _with_exact_text(grant_inventory_item(connection, character_id, output, quantity, event_id))
    result["message"] = f"你花费 {cost} 铜币制作了{ITEM_CATALOG[output]['name']} × {quantity}。"
    return result


def _earn(connection, character_id, activity_id, rule, bonus, event_id, random_source):
    roll = (random_source or secrets.SystemRandom().random)()
    if type(roll) not in (int, float) or not 0 <= roll < 1 or not math.isfinite(roll):
        raise GameActionError("INTERNAL_ERROR", "技能检定随机源异常", 500)
    die = 1 + int(roll * 20)
    skill_id = rule["skill_id"]
    success = die + bonus >= rule["dc"]
    reward = rule["reward_copper"] if success else 0
    result = {
        "activity_id": activity_id, "skill_id": skill_id, "die": die, "bonus": bonus,
        "dc": rule["dc"], "success": success, "reward_copper": reward,
        "message": f"{rule['name']}检定{'成功' if success else '失败'}，获得 {reward} 铜币。",
    }
    if reward:
        result["balance_after"] = apply_currency_delta(connection, character_id, reward, "income.start", event_id)
    return result


def freeze_income(character, state, payload):
    """Freeze the accepted check, not the random roll. Zero duration is the legacy immediate mode."""
    fields = ("activity_id", "activity_version") if "activity_version" in payload else ("activity_id",)
    validate_intent(payload, *fields)
    key = payload["activity_id"]
    rule = INCOME_ACTIVITIES.get(key)
    if not INCOME_ACTIVITIES:
        raise GameActionError("ACTION_NOT_ALLOWED", "工作尚未开放", 409)
    if key not in INCOME_ACTIVITIES:
        raise GameActionError("CONTENT_NOT_FOUND", "工作不存在", 404)
    if not _valid_rule("income.start", rule):
        logging.getLogger(__name__).error("Invalid configuration for income.start/%s", key)
        raise GameActionError("INTERNAL_ERROR", "工作配置异常，本次未结算", 500)
    if not _eligible(rule, character, state["current_location_id"]):
        raise GameActionError("ACTION_NOT_ALLOWED", "当前地点、职业或等级不满足条件", 409)
    bonus = _skill_bonuses(character).get(rule["skill_id"])
    if bonus is None:
        raise GameActionError("INTERNAL_ERROR", "角色技能数据异常，本次未结算", 500)
    version = _activity_version(key, rule, bonus)
    if payload.get("activity_version", version) != version:
        raise GameActionError("INCOME_ACTIVITY_CHANGED", "工作条件已变化，本次未进行检定，请重新确认。", 409)
    return {"kind": "income", "target_id": key, "bonus": bonus, "version": version,
            "duration_seconds": rule.get("duration_seconds", 0),
            **{k: rule[k] for k in ("name", "dc", "skill_id", "reward_copper", "advance_time")}}


def settle_income(connection, character, state, terms, event_id, random_source):
    result = _earn(connection, character["id"], terms["target_id"], terms, terms["bonus"], event_id, random_source)
    period = TIME_OF_DAY_NEXT[state["time_of_day"]] if terms["advance_time"] else state["time_of_day"]
    connection.execute("""
        UPDATE game_states SET state_version = state_version + 1, time_of_day = ?, updated_at = ?
        WHERE character_id = ?
    """, (period, utc_now(), character["id"]))
    return _with_exact_text({**result, "time_of_day": period})


def execute_economy(connection: sqlite3.Connection, character, state, action, payload, event_id, random_source):
    character_id = character["id"]
    time_of_day = state["time_of_day"]
    if action == "income.start":
        return settle_income(connection, character, state, freeze_income(character, state, payload), event_id, random_source)
    if action == "currency.exchange":
        result = exchange_currency(connection, character_id, payload)
    else:
        field, version_field, definitions = CATALOGS[action]
        # Older clients can omit the catalog version. The adventure page
        # echoes the version it displayed and leaves settlement to the server.
        fields = (field, version_field) if version_field in payload else (field,)
        validate_intent(payload, *fields, quantity=action == "shop.buy")
        key = payload[field]
        confirmed_version = payload.get(version_field)
        if not definitions:
            raise GameActionError("ACTION_NOT_ALLOWED", "该功能尚未开放", 409)
        if key not in definitions:
            raise GameActionError("CONTENT_NOT_FOUND", "指定的内容不存在", 404)
        rule = definitions[key]
        if not _valid_rule(action, rule):
            logging.getLogger(__name__).error("Invalid configuration for %s/%s", action, key)
            raise GameActionError("INTERNAL_ERROR", "经济规则配置异常，本次未结算", 500)
        if not _eligible(rule, character, state["current_location_id"]):
            raise GameActionError("ACTION_NOT_ALLOWED", "当前地点、职业或等级不满足条件", 409)
        if action == "shop.buy":
            if confirmed_version is not None and confirmed_version != _offer_version(key, rule):
                raise GameActionError("SHOP_OFFER_CHANGED", "商品或价格已变化，本次未扣款，请重新确认。", 409)
            result = _buy(connection, character_id, key, rule, payload["quantity"], event_id)
        elif action == "craft.start":
            if confirmed_version is not None and confirmed_version != _recipe_version(key, rule):
                raise GameActionError("CRAFT_RECIPE_CHANGED", "配方已变化，本次未消耗材料或铜币，请重新确认。", 409)
            result = _craft(connection, character_id, key, rule, event_id)
        if rule.get("advance_time"):
            time_of_day = TIME_OF_DAY_NEXT[time_of_day]
    connection.execute("""
        UPDATE game_states SET state_version = state_version + 1, time_of_day = ?, updated_at = ?
        WHERE character_id = ?
    """, (time_of_day, utc_now(), character_id))
    return _with_exact_text({**result, "time_of_day": time_of_day})
