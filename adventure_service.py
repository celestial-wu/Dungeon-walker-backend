"""Persistent activity lifecycle. GET is observational, a write resolves at most one due round."""

from __future__ import annotations

import json
import time
import uuid

try:
    from .battle_service import execute_battle
    from .db import utc_now
    from .economy_service import freeze_income, settle_income
    from .game_catalog import ADVENTURE_RULES, DEFAULT_SITES, MAX_INJURIES
    from .recovery_service import auto_recover, below, recovery_policy
    from .game_errors import GameActionError, validate_intent
    from .site_service import freeze_site, site_options
except ImportError:
    from battle_service import execute_battle
    from db import utc_now
    from economy_service import freeze_income, settle_income
    from game_catalog import ADVENTURE_RULES, DEFAULT_SITES, MAX_INJURIES
    from recovery_service import auto_recover, below, recovery_policy
    from game_errors import GameActionError, validate_intent
    from site_service import freeze_site, site_options


STOP_MESSAGES = {
    "cancelled": "已取消未到期的一轮，先前收益保留。",
    "requested": "本轮已到期，结算后停止。",
    "limit": "已完成计划轮数。",
    "offline_limit": "已达到离线补算上限，剩余轮次已停止。",
    "exhausted": "生命值耗尽，请回营恢复。",
    "injuries": "伤势已满，停止危险探索。",
    "threshold": "生命低于设定阈值，停止探索。",
    "encounter": "首战已完成，后续普通探索需重新选择。",
    "lost": "倒地，本轮未获奖励。可免费护送回营。",
    "fled": "撤离，本轮未获奖励。可通过旅行免费回营。",
}


def server_now_ms(clock=None):
    return int((clock or time.time)() * 1000)


def _public(run):
    terms = json.loads(run["snapshot_json"])
    result = {key: run[key] for key in (
        "run_id", "kind", "target_id", "location_id", "status", "round_no", "round_limit",
        "due_at", "stop_reason", "started_at", "ended_at",
    )}
    result.update(name=terms["name"], duration_seconds=terms["duration_seconds"], run_version=run["version"],
                  policy=json.loads(run["policy_json"]), reason=STOP_MESSAGES.get(run["stop_reason"], ""))
    return result


def adventure_view(connection, character, state, clock=None):
    last = connection.execute("""
        SELECT * FROM adventure_runs WHERE character_id = ?
        ORDER BY (ended_at IS NULL) DESC, started_at DESC, rowid DESC LIMIT 1
    """, (character["id"],)).fetchone()
    return {
        "server_time_ms": server_now_ms(clock), "max_rounds": ADVENTURE_RULES["max_rounds"],
        "offline_rounds": ADVENTURE_RULES["offline_rounds"],
        "run": _public(last) if last else None, "sites": site_options(connection, character, state),
    }


def _new_round(connection, run_id, number, due):
    connection.execute("""
        INSERT INTO adventure_rounds(run_id, round_no, due_at, status) VALUES (?, ?, ?, 'waiting')
    """, (run_id, number, due))


def _run(connection, cid, run_id):
    return connection.execute("SELECT * FROM adventure_runs WHERE character_id = ? AND run_id = ?",
                              (cid, run_id)).fetchone()


def _begin(connection, character, state, terms, count, policy, now):
    if terms["kind"] == "explore" and state["hp_current"] <= 0:
        raise GameActionError("ACTION_NOT_ALLOWED", "生命值为零时不能探索", 409)
    duration = terms["duration_seconds"]
    if type(duration) is not int or not 1 <= duration <= 86400:
        raise GameActionError("ACTION_NOT_ALLOWED", "该行动未配置有效时长", 409)
    if type(count) is not int or not 1 <= count <= ADVENTURE_RULES["max_rounds"]:
        raise GameActionError("VALIDATION_FAILED", "轮数超出范围", 422)
    cid = character["id"]
    run_id = str(uuid.uuid4())
    due = now + duration * 1000
    policy = {**policy, "offline_rounds": ADVENTURE_RULES["offline_rounds"]}
    connection.execute("""
        INSERT INTO adventure_runs(run_id, character_id, kind, target_id, location_id, status,
                                   round_no, round_limit, due_at, snapshot_json, policy_json, started_at)
        VALUES (?, ?, ?, ?, ?, 'waiting', 1, ?, ?, ?, ?, ?)
    """, (run_id, cid, terms["kind"], terms["target_id"], state["current_location_id"], count, due,
          json.dumps(terms, ensure_ascii=False), json.dumps(policy, ensure_ascii=False), now))
    _new_round(connection, run_id, 1, due)
    connection.execute("""
        UPDATE game_states SET active_run_id = ?, state_version = state_version + 1, updated_at = ?
        WHERE character_id = ?
    """, (run_id, utc_now(), cid))
    return {"run": _public(_run(connection, cid, run_id)), "message": f"开始{terms['name']}，共 {count} 轮。"}


def start_run(connection, character, state, payload, now):
    kind = payload.get("kind")
    if kind not in ("explore", "income"):
        raise GameActionError("VALIDATION_FAILED", "行动类型必须是探索或工作", 422)
    field = "site_id" if kind == "explore" else "activity_id"
    policy = recovery_policy(payload) if kind == "explore" else {}
    excluded = {"kind", "rounds", "recovery"} if kind == "explore" else {"kind", "rounds"}
    choice = {key: value for key, value in payload.items() if key not in excluded}
    validate_intent(choice, field, "preview_version")
    if kind == "explore":
        terms = freeze_site(connection, character, state, payload[field])
        if payload["preview_version"] != terms["version"]:
            raise GameActionError("SITE_CHANGED", "探索条件已变化，请重新确认", 409)
        if below(state["hp_current"], state["hp_maximum"], policy["below_percent"]):
            raise GameActionError("ACTION_NOT_ALLOWED", "生命已低于撤退阈值，请先恢复或调整设置", 409)
    else:
        terms = freeze_income(character, state, {"activity_id": payload[field],
                                                 "activity_version": payload["preview_version"]})
    return _begin(connection, character, state, terms, payload.get("rounds", 1), policy, now)


def start_legacy(connection, character, state, action, payload, event_id, random_source, now, settle_exploration):
    """A published timed definition must not be bypassable by older clients."""
    if action == "income.start":
        terms = freeze_income(character, state, payload)
        if not terms["duration_seconds"]:
            return settle_income(connection, character, state, terms, event_id, random_source)
    else:
        validate_intent(payload, "location_id")
        if payload["location_id"] != state["current_location_id"]:
            raise GameActionError("ACTION_NOT_ALLOWED", "只能探索当前地点", 409)
        if not ADVENTURE_RULES["exploration_seconds"]:
            return settle_exploration(connection, character, state, payload, event_id, random_source)
        terms = freeze_site(connection, character, state, DEFAULT_SITES.get(payload["location_id"]))
    return _begin(connection, character, state, terms, 1, {}, now)


def _close(connection, run, reason, now):
    status = "completed" if reason == "limit" else "stopped"
    connection.execute("""
        UPDATE adventure_runs SET status = ?, ended_at = ?, stop_reason = ?, version = version + 1
        WHERE run_id = ?
    """, (status, now, reason, run["run_id"]))
    connection.execute("UPDATE game_states SET active_run_id = NULL WHERE character_id = ?",
                       (run["character_id"],))


def finish_round(connection, run, terms, result, event_id, now, stop=False):
    """Settlement already incremented the character version once in the same transaction."""
    interval = terms["duration_seconds"] * 1000
    number = run["round_no"]
    due = run["due_at"] + interval
    behind = run["overdue_count"] + 1 if due <= now else 0
    policy = json.loads(run["policy_json"])
    reason = None
    if stop:
        reason = "requested"
    elif not result.get("hp_after", 1):
        reason = "exhausted"
    elif result.get("injuries_after", 0) >= MAX_INJURIES:
        reason = "injuries"
    elif run["kind"] == "explore" and below(result["hp_after"], result["hp_maximum_after"],
                                             policy.get("below_percent", 0)):
        reason = "threshold"
    elif number >= run["round_limit"]:
        reason = "limit"
    elif terms.get("encounter"):
        reason = "encounter"
    elif behind >= policy["offline_rounds"]:
        reason = "offline_limit"
    if reason:
        _close(connection, run, reason, now)
        result["message"] += " " + STOP_MESSAGES[reason]
        if reason in ("exhausted", "injuries", "threshold") and policy.get("auto_rest"):
            result["recovery"] = auto_recover(connection, run["character_id"], event_id)
            result["message"] += " " + result["recovery"]["message"]
    else:
        connection.execute("""
            UPDATE adventure_runs SET status = 'waiting', round_no = round_no + 1, version = version + 1,
                   due_at = ?, overdue_count = ? WHERE run_id = ?
        """, (due, behind, run["run_id"]))
        _new_round(connection, run["run_id"], number + 1, due)
    connection.execute("""
        UPDATE adventure_rounds SET event_id = ?, status = 'settled', result_json = ?
        WHERE run_id = ? AND round_no = ?
    """, (event_id, json.dumps(result, ensure_ascii=False), run["run_id"], number))
    return {**result, "settled_round": number, "run": _public(_run(connection, run["character_id"], run["run_id"]))}


def advance_run(connection, character, state, action, payload, event_id, random_source, now, settle_exploration):
    if (set(payload) != {"run_id", "round_no", "run_version"} or not isinstance(payload["run_id"], str)
            or any(type(payload[k]) is not int or payload[k] < 1 for k in ("round_no", "run_version"))):
        raise GameActionError("VALIDATION_FAILED", "请提供行动编号、轮次和版本", 422)
    run = _run(connection, character["id"], payload["run_id"])
    if (not run or run["status"] != "waiting" or run["run_id"] != state.get("active_run_id")
            or run["version"] != payload["run_version"] or run["round_no"] != payload["round_no"]):
        raise GameActionError("RUN_CHANGED", "行动或轮次已变化，请重新同步", 409)
    stop = action == "adventure.stop"
    if now < run["due_at"]:
        if not stop:
            raise GameActionError("ROUND_NOT_DUE", "本轮尚未到期", 409)
        connection.execute("""
            UPDATE adventure_rounds SET status = 'cancelled', event_id = ? WHERE run_id = ? AND round_no = ?
        """, (event_id, run["run_id"], run["round_no"]))
        connection.execute("""
            UPDATE game_states SET state_version = state_version + 1, updated_at = ? WHERE character_id = ?
        """, (utc_now(), character["id"]))
        _close(connection, run, "cancelled", now)
        return {"message": STOP_MESSAGES["cancelled"], "run": _public(_run(connection, character["id"], run["run_id"]))}
    terms = json.loads(run["snapshot_json"])
    if terms.get("encounter"):
        source = {"kind": "explore", "run_id": run["run_id"], "round_no": run["round_no"],
                  "site_id": run["target_id"], "name": terms["name"], "stop_after": stop}
        result = execute_battle(connection, character, state, "battle.start", {}, event_id, random_source,
                                encounter=terms["encounter"], source=source)
        connection.execute("""
            UPDATE adventure_rounds SET status='battle', battle_id=?, event_id=? WHERE run_id=? AND round_no=?
        """, (int(result["battle_id"]), event_id, run["run_id"], run["round_no"]))
        connection.execute("UPDATE adventure_runs SET status='battle',version=version+1 WHERE run_id=?",
                           (run["run_id"],))
        return {**result, "run": _public(_run(connection, character["id"], run["run_id"]))}
    if run["kind"] == "income":
        result = settle_income(connection, character, state, terms, event_id, random_source)
    else:
        result = settle_exploration(connection, character, state, {"location_id": run["location_id"]},
                                    event_id, random_source, terms=terms)
    return finish_round(connection, run, terms, result, event_id, now, stop)


def settle_battle_run(connection, character, state, result, event_id, now, settle_exploration):
    source = result["source"]
    run = _run(connection, character["id"], source["run_id"])
    if (not run or run["status"] != "battle" or run["run_id"] != state.get("active_run_id")
            or run["round_no"] != source["round_no"] or not connection.execute("""
                SELECT 1 FROM adventure_rounds WHERE run_id=? AND round_no=? AND status='battle' AND battle_id=?
            """, (source["run_id"], source["round_no"], int(result["battle_id"]))).fetchone()):
        raise GameActionError("RUN_CHANGED", "战斗来源已变化，回合未结算", 409)
    if result["status"] == "won":
        terms = json.loads(run["snapshot_json"])
        outcome = settle_exploration(connection, character, state, {"location_id": run["location_id"]},
                                     event_id, terms=terms)
        summary = finish_round(connection, run, terms, outcome, event_id, now, source["stop_after"])
        result["settlement"] = summary
        result["message"] += (f" 生命 {summary['hp_after']}/{summary['hp_maximum_after']}，"
                              f"获得 {summary['experience_awarded']} XP。 " + summary["message"])
    else:
        _close(connection, run, result["status"], now)
        result["message"] += " " + STOP_MESSAGES[result["status"]]
        if result["status"] == "lost" and json.loads(run["policy_json"]).get("auto_rest"):
            result["recovery"] = auto_recover(connection, character["id"], event_id)
            result["message"] += " " + result["recovery"]["message"]
        connection.execute("""
            UPDATE adventure_rounds SET status=?,event_id=?,result_json=? WHERE run_id=? AND round_no=?
        """, (result["status"], event_id, json.dumps(result, ensure_ascii=False), run["run_id"], run["round_no"]))
    result["run"] = _public(_run(connection, character["id"], run["run_id"]))
