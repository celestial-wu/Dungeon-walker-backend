"""Battle decisions are server-side and leave a trace for each skipped candidate."""

try:
    from .game_catalog import item_heal_hp
    from .game_errors import GameActionError
except ImportError:
    from game_catalog import item_heal_hp
    from game_errors import GameActionError


BASIC_NAMES = {"careful": "谨慎", "balanced": "均衡", "aggressive": "激进"}
ACTION_NAMES = {"attack": "普通攻击", "use": "使用蓝芦敷料", "flee": "撤离"}


def freeze_strategy(connection, state):
    return {"tactic_id": state["tactic_id"], "version": "basic-1", "heal_hp": item_heal_hp("reed-wrap")}


def bandages(connection, cid, player, strategy):
    stack = connection.execute("""
        SELECT s.*, s.quantity - EXISTS(
            SELECT 1 FROM character_equipment e WHERE e.inventory_stack_id=s.id
        ) AS free
        FROM inventory_stacks s
        WHERE s.character_id=? AND s.container_id='inventory' AND s.item_id='reed-wrap'
        ORDER BY free DESC, s.id LIMIT 1
    """, (cid,)).fetchone()
    count = stack["free"] if stack else 0
    heal = strategy.get("heal_hp", item_heal_hp("reed-wrap")) or 0
    reason = ("尚未开放战斗敷料" if not heal else "生命已满" if player["hp_current"] >= player["hp_maximum"]
              else "背包没有可用敷料" if not count else "")
    return stack, {"item_id": "reed-wrap", "available": count, "heal_hp": heal, "reason": reason}


def basic_choice(strategy, player, supplies, manual=None):
    tactic = strategy["tactic_id"]
    hp, maximum = player["hp_current"], player["hp_maximum"]
    attempts = []
    if manual:
        candidates = [(manual, "手动选择")]
    else:
        candidates = []
        if tactic == "careful" and hp * 3 <= maximum:
            candidates.append(("flee", "生命不高于三分之一"))
        if tactic in ("careful", "balanced") and hp * 2 < maximum:
            candidates.append(("use", "生命低于一半"))
        candidates.append(("attack", "优先进攻" if tactic == "aggressive" else "常规进攻"))
    for action, reason in candidates:
        skip = supplies["reason"] if action == "use" else ""
        if skip:
            if manual:
                raise GameActionError("ACTION_NOT_ALLOWED", skip, 409)
            attempts.append({"action": action, "reason": skip})
            continue
        description = "手动" if manual else BASIC_NAMES[tactic] + "自动"
        for attempt in attempts:
            description += " · 跳过" + ACTION_NAMES[attempt["action"]] + "（" + attempt["reason"] + "）"
        return {"source": "manual" if manual else "basic", "action": action, "reason": reason,
                "tactic_id": tactic, "version": strategy["version"], "skipped": attempts,
                "message": description + " · " + reason + "，" + ACTION_NAMES[action]}
    raise GameActionError("NO_BATTLE_ACTION", "没有可执行的候选动作，请手动选择", 409)
