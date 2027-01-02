"""One player, one NPC. Each action runs in the game action transaction."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets

try:
    from .inventory_service import consume_stack
    from .tactics_service import bandages, basic_choice, freeze_strategy
    from .db import utc_now
    from .game_catalog import BATTLE_ENCOUNTERS, TRAVEL_LOCATIONS
    from .game_errors import GameActionError, validate_intent
    from .game_state import MAX_JS_SAFE_INTEGER
except ImportError:
    from inventory_service import consume_stack
    from tactics_service import bandages, basic_choice, freeze_strategy
    from db import utc_now
    from game_catalog import BATTLE_ENCOUNTERS, TRAVEL_LOCATIONS
    from game_errors import GameActionError, validate_intent
    from game_state import MAX_JS_SAFE_INTEGER


TURN_ACTIONS = {"battle.attack", "battle.use", "battle.flee", "battle.auto"}


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 128


def _valid_rule(key, rule):
    if not _text(key) or not isinstance(rule, dict) or set(rule) != {
        "ruleset", "location_id", "name", "hp", "armor_class", "attack_bonus", "damage_die",
        "damage_type", "resistances", "player_ability", "player_damage_die", "player_damage_type",
    }:
        return False
    return (
        rule["ruleset"] == "basic-v1"
        and all(_text(rule[field]) for field in ("name", "location_id", "damage_type", "player_damage_type"))
        and rule["location_id"] in TRAVEL_LOCATIONS
        and rule["player_ability"] in ("str", "dex", "con", "int", "wis", "cha")
        and type(rule["hp"]) is int and 1 <= rule["hp"] <= MAX_JS_SAFE_INTEGER
        and type(rule["armor_class"]) is int and 1 <= rule["armor_class"] <= MAX_JS_SAFE_INTEGER
        and type(rule["attack_bonus"]) is int and abs(rule["attack_bonus"]) <= MAX_JS_SAFE_INTEGER - 20
        and all(type(rule[key]) is int and 2 <= rule[key] <= 100 for key in ("damage_die", "player_damage_die"))
        and isinstance(rule["resistances"], list) and all(_text(item) for item in rule["resistances"])
    )


def _preview(key, rule):
    version = hashlib.sha256(json.dumps(rule, sort_keys=True).encode()).hexdigest()
    return {
        "encounter_id": key, "encounter_version": version, "name": rule["name"],
        "hp": rule["hp"], "armor_class": rule["armor_class"],
        "damage_die": rule["damage_die"], "damage_type": rule["damage_type"],
        "player_damage_die": rule["player_damage_die"], "player_damage_type": rule["player_damage_type"],
    }


def _participants(connection, battle_id):
    rows = connection.execute("""
        SELECT role, name, hp_current, hp_maximum, hp_temporary, armor_class, attack_bonus,
               damage_die, damage_type, resistant
        FROM battle_participants WHERE battle_id = ?
    """, (battle_id,))
    return {row["role"]: dict(row) for row in rows}


def _context(connection, battle_id):
    row = connection.execute("SELECT * FROM battle_context WHERE battle_id=?", (battle_id,)).fetchone()
    if not row:
        raise GameActionError("BATTLE_TURN_CONFLICT", "战斗记录不完整，无法继续", 409)
    return {"source": json.loads(row["source_json"]), "strategy": json.loads(row["strategy_json"]),
            "runtime": json.loads(row["runtime_json"]), "outcome": row["outcome"]}


def battle_view(connection, character_id, location_id):
    """Only fetch the latest session and its last event, including after a reload."""
    session = connection.execute("""
        SELECT id, encounter_id, location_id, status, round_no, turn, version
        FROM battle_sessions WHERE character_id = ? ORDER BY id DESC LIMIT 1
    """, (character_id,)).fetchone()
    battle = None
    if session:
        last = connection.execute("""
            SELECT detail_json FROM battle_events WHERE battle_id = ? AND version = ?
        """, (session["id"], session["version"])).fetchone()
        context = _context(connection, session["id"])
        battle = {
            "battle_id": str(session["id"]), "battle_version": session["version"],
            "encounter_id": session["encounter_id"], "location_id": session["location_id"],
            "status": context["outcome"] or session["status"], "round": session["round_no"], "turn": session["turn"],
            "source": context["source"], "strategy": context["strategy"],
            "participants": _participants(connection, session["id"]), "last_event": json.loads(last[0]),
        }
        if battle["status"] == "active":
            player = battle["participants"]["player"]
            _, battle["supplies"] = bandages(connection, character_id, player, context["strategy"])
            battle["next_decision"] = basic_choice(context["strategy"], player, battle["supplies"])
    encounters = []
    if not session or session["status"] != "active":
        for key, rule in BATTLE_ENCOUNTERS.items():
            if not _valid_rule(key, rule):
                logging.getLogger(__name__).error("Invalid battle encounter: %r", key)
            elif rule["location_id"] == location_id:
                encounters.append(_preview(key, rule))
    return {"battle": battle, "encounters": encounters}


def battle_report_page(connection, character_id, battle_id, before, limit):
    """Read immutable battle events in descending version order."""
    if (not isinstance(battle_id, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", battle_id, re.ASCII)
            or int(battle_id) > 2**63 - 1):
        raise GameActionError("VALIDATION_FAILED", "战斗编号无效", 422)
    numeric_battle_id = int(battle_id)
    if before is not None:
        if (not isinstance(before, str) or not re.fullmatch(r"[1-9][0-9]{0,15}", before, re.ASCII)
                or int(before) > MAX_JS_SAFE_INTEGER):
            raise GameActionError("VALIDATION_FAILED", "战报游标无效", 422)
        anchor = int(before)

    exists = connection.execute(
        "SELECT 1 FROM battle_sessions WHERE id = ? AND character_id = ?",
        (numeric_battle_id, character_id),
    ).fetchone()
    if not exists:
        raise GameActionError("BATTLE_NOT_FOUND", "战斗不存在", 404)
    if before is not None and not connection.execute(
        "SELECT 1 FROM battle_events WHERE battle_id = ? AND version = ?",
        (numeric_battle_id, anchor),
    ).fetchone():
        raise GameActionError("VALIDATION_FAILED", "战报游标已失效，请重新读取", 422)

    cursor = "AND version < ?" if before is not None else ""
    parameters = (numeric_battle_id, anchor, limit + 1) if before is not None else (numeric_battle_id, limit + 1)
    rows = connection.execute(f"""
        SELECT version, action, detail_json, created_at FROM battle_events
        WHERE battle_id = ? {cursor} ORDER BY version DESC LIMIT ?
    """, parameters).fetchall()
    page = rows[:limit]
    return {
        "battle_id": str(numeric_battle_id),
        "events": [
            {"version": row["version"], "action": row["action"],
             "detail": json.loads(row["detail_json"]), "created_at": row["created_at"]}
            for row in page
        ],
        "next_cursor": str(page[-1]["version"]) if len(rows) > limit else None,
    }


def _start(connection, character, state, payload, now, encounter=None, source=None):
    if encounter is None:
        validate_intent(payload, "encounter_id", "encounter_version")
        key = payload["encounter_id"]
        if key not in BATTLE_ENCOUNTERS:
            raise GameActionError("CONTENT_NOT_FOUND", "该对手不存在或已下架", 404)
        rule = BATTLE_ENCOUNTERS[key]
        source = {"kind": "practice"}
    else:
        key, rule = encounter["id"], encounter["rule"]
    if not _valid_rule(key, rule):
        raise GameActionError("INTERNAL_ERROR", "战斗配置异常，无法开战", 500)
    version = _preview(key, rule)["encounter_version"]
    if encounter is None and version != payload["encounter_version"]:
        raise GameActionError("ENCOUNTER_CHANGED", "对手信息已变化，请重新确认", 409)
    if state["current_location_id"] != rule["location_id"] or state["hp_current"] <= 0:
        raise GameActionError("ACTION_NOT_ALLOWED", "当前地点或生命值不允许开战", 409)

    # Freeze both attacks and defences. The live catalog is never consulted mid-fight.
    derived = json.loads(character["derived_stats_json"])
    bonus = derived["ability_modifiers"][rule["player_ability"]] + derived["proficiency_bonus"]
    battle_id = connection.execute("""
        INSERT INTO battle_sessions
            (character_id, encounter_id, encounter_version, location_id, status, round_no, turn, version, created_at)
        VALUES (?, ?, ?, ?, 'active', 1, 'player', 1, ?)
    """, (character["id"], key, version, rule["location_id"], now)).lastrowid
    connection.executemany("""
        INSERT INTO battle_participants
            (battle_id, role, name, hp_maximum, hp_current, hp_temporary, armor_class, attack_bonus,
             damage_die, damage_type, resistant)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, [
        (battle_id, "player", character["name"], state["hp_maximum"], state["hp_current"], state["hp_temporary"],
         derived["armor_class"], bonus, rule["player_damage_die"], rule["player_damage_type"],
         rule["damage_type"] in derived["resistances"]),
        (battle_id, "npc", rule["name"], rule["hp"], rule["hp"], 0, rule["armor_class"], rule["attack_bonus"],
         rule["damage_die"], rule["damage_type"], rule["player_damage_type"] in rule["resistances"]),
    ])
    strategy = freeze_strategy(connection, state)
    connection.execute("""
        INSERT INTO battle_context(battle_id,source_json,strategy_json) VALUES (?,?,?)
    """, (battle_id, json.dumps(source, ensure_ascii=False), json.dumps(strategy, ensure_ascii=False)))
    origin = source.get("name", "独立陪练") + " · "
    return {
        "battle_id": str(battle_id), "battle_version": 1, "round": 1, "status": "active",
        "source": source, "strategy": strategy, "participants": _participants(connection, battle_id),
        "encounter_id": key, "strikes": [], "message": origin + f"你与{rule['name']}开始战斗。轮到你行动。",
    }


def _roll(sides, random_source):
    if random_source is None:
        return secrets.randbelow(sides) + 1
    value = random_source()
    if type(value) not in (int, float) or not 0 <= value < 1:
        raise GameActionError("INTERNAL_ERROR", "战斗掷骰失败，回合未结算", 500)
    return int(value * sides) + 1


def _strike(actor, target, random_source):
    die = _roll(20, random_source)
    total = die + actor["attack_bonus"]
    hit = die == 20 or (die != 1 and total >= target["armor_class"])
    raw = _roll(actor["damage_die"], random_source) if hit else 0
    damage = raw // 2 if target["resistant"] else raw
    absorbed = min(damage, target["hp_temporary"])
    lost = min(damage - absorbed, target["hp_current"])
    target["hp_temporary"] -= absorbed
    target["hp_current"] -= lost
    return {
        "actor": actor["role"], "target": target["role"], "die": die, "attack_bonus": actor["attack_bonus"],
        "total": total, "armor_class": target["armor_class"], "hit": hit,
        "damage_die": actor["damage_die"], "damage_roll": raw, "damage_type": actor["damage_type"],
        "resisted": bool(target["resistant"]), "damage": damage, "absorbed": absorbed,
        "hp_lost": lost, "hp_after": target["hp_current"], "temporary_after": target["hp_temporary"],
    }


def _turn(connection, state, action, payload, now, random_source):
    validate_intent({k: v for k, v in payload.items() if k != "battle_version"}, "battle_id")
    version = payload.get("battle_version")
    if type(version) is not int or not 1 <= version <= MAX_JS_SAFE_INTEGER:
        raise GameActionError("VALIDATION_FAILED", "战斗版本必须是正整数", 422)
    battle_id = state["active_battle_id"]
    if battle_id is None or payload["battle_id"] != str(battle_id):
        raise GameActionError("ACTION_NOT_ALLOWED", "该战斗未进行或已结束", 409)
    session = connection.execute("""
        SELECT * FROM battle_sessions WHERE id = ? AND character_id = ?
    """, (battle_id, state["character_id"])).fetchone()
    if (not session or session["status"] != "active" or session["turn"] != "player"
            or session["location_id"] != state["current_location_id"] or session["version"] != version):
        raise GameActionError("BATTLE_TURN_CONFLICT", "战斗回合已变化，请刷新后再行动", 409)
    fighters = _participants(connection, battle_id)
    player, npc = fighters["player"], fighters["npc"]
    if (player["hp_current"] != state["hp_current"] or player["hp_temporary"] != state["hp_temporary"]
            or min(player["hp_current"], npc["hp_current"]) <= 0):
        raise GameActionError("ACTION_NOT_ALLOWED", "参战者生命状态异常，回合未结算", 409)

    context = _context(connection, battle_id)
    strategy = context["strategy"]
    stack, supplies = bandages(connection, state["character_id"], player, strategy)
    decision = basic_choice(strategy, player, supplies, None if action == "battle.auto" else action.split(".")[1])
    selected = decision["action"]
    messages = [decision["message"]]
    consumed = None
    if selected == "use":
        consume_stack(connection, state["character_id"], stack, 1)
        gain = min(supplies["heal_hp"], player["hp_maximum"] - player["hp_current"])
        player["hp_current"] += gain
        consumed = {"item_id": "reed-wrap", "quantity": 1, "hp_gained": gain, "remaining": supplies["available"] - 1}
        messages.append(f"消耗 1 份敷料，恢复 {gain} HP")
    strikes = [_strike(player, npc, random_source)] if selected == "attack" else []
    if npc["hp_current"] and selected != "flee":
        strikes.append(_strike(npc, player, random_source))
    status = "fled" if selected == "flee" else "won" if not npc["hp_current"] else "lost" if not player["hp_current"] else "active"
    active = status == "active"
    if not active:
        connection.execute("UPDATE battle_context SET outcome=? WHERE battle_id=?", (status, battle_id))
    connection.executemany("""
        UPDATE battle_participants SET hp_current = ?, hp_temporary = ? WHERE battle_id = ? AND role = ?
    """, [(row["hp_current"], row["hp_temporary"], battle_id, row["role"]) for row in fighters.values()])
    connection.execute("""
        UPDATE battle_sessions SET version = version + 1, round_no = round_no + ?, turn = ?, status = ?, ended_at = ?
        WHERE id = ?
    """, (int(active), "player" if active else None, "lost" if status == "fled" else status,
          None if active else now, battle_id))
    state["hp_current"], state["hp_temporary"] = player["hp_current"], player["hp_temporary"]
    for strike in strikes:
        name = "你" if strike["actor"] == "player" else npc["name"]
        messages.append(f"{name}造成 {strike['damage']} 点伤害" if strike["hit"] else f"{name}未命中")
    ending = {"won": "你获胜了。", "lost": "你已倒地，请回营休息。", "fled": "已安全撤离。", "active": ""}[status]
    return {
        "battle_id": str(battle_id), "battle_version": version + 1, "round": session["round_no"],
        "status": status, "strikes": strikes, "decision": decision, "source": context["source"],
        "participants": fighters, "consumed": consumed,
        "message": f"第 {session['round_no']} 回合，" + "，".join(messages) + "。" + ending,
    }


def execute_battle(connection, character, state, action, payload, event_id, random_source, *,
                   encounter=None, source=None, on_end=None):
    now = utc_now()
    if action == "battle.start":
        result = _start(connection, character, state, payload, now, encounter, source)
    else:
        result = _turn(connection, state, action, payload, now, random_source)
    battle_id = int(result["battle_id"])
    ending_run = result["status"] != "active" and result["source"]["kind"] == "explore"
    # A victorious source round writes HP, level gains and the single character version bump.
    settles = ending_run and result["status"] == "won"
    connection.execute("""
        UPDATE game_states SET active_battle_id = ?, hp_current = ?, hp_temporary = ?,
            state_version = state_version + ?, updated_at = ? WHERE character_id = ?
    """, (battle_id if result["status"] == "active" else None, state["hp_current"], state["hp_temporary"],
          int(not settles), now, character["id"]))
    if ending_run:
        on_end(result)
    connection.execute("""
        INSERT INTO battle_events (battle_id, version, action_event_id, action, detail_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (battle_id, result["battle_version"], event_id, action, json.dumps(result, ensure_ascii=False), now))
    return result
