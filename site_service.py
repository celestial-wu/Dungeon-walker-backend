"""Exploration previews and the exact server-owned contract stored with a run."""

import hashlib
import json

try:
    from .db import utc_now
    from .game_catalog import EXPLORATION_SITES, ITEM_CATALOG, MAX_INJURIES, BATTLE_ENCOUNTERS
    from .game_catalog import (
        ADVENTURE_RULES, EXPLORATION_ALLOWED_LOCATION_IDS, EXPLORATION_CURRENCY_REWARDS,
        EXPLORATION_ITEM_REWARDS, EXPLORATION_RULES, TRAVEL_LOCATIONS,
    )
    from .game_errors import GameActionError
except ImportError:
    from db import utc_now
    from game_catalog import EXPLORATION_SITES, ITEM_CATALOG, MAX_INJURIES, BATTLE_ENCOUNTERS
    from game_catalog import (
        ADVENTURE_RULES, EXPLORATION_ALLOWED_LOCATION_IDS, EXPLORATION_CURRENCY_REWARDS,
        EXPLORATION_ITEM_REWARDS, EXPLORATION_RULES, TRAVEL_LOCATIONS,
    )
    from game_errors import GameActionError


def _tracks(connection, cid):
    return {row["site_id"]: row for row in connection.execute(
        "SELECT * FROM site_progress WHERE character_id = ?", (cid,)
    )}


def _restriction(site, tracks, character, state):
    required = site.get("requires")
    if required and (required not in tracks or tracks[required]["progress"] < 100):
        return "先完成「" + EXPLORATION_SITES[required]["name"] + "」的全部探索"
    if character["level"] < site["minimum_level"]:
        return f"需要 {site['minimum_level']} 级"
    if site.get("first_encounter") and site["first_encounter"] not in BATTLE_ENCOUNTERS:
        return "该点的遭遇暂未开放"
    if state["hp_current"] <= 0:
        return "生命值不足，请先回营休息"
    if state["injuries"] >= MAX_INJURIES:
        return "伤势已满，请先回营长休"
    return ""


def freeze_site(connection, character, state, site_id):
    location_id = state["current_location_id"]
    site = EXPLORATION_SITES.get(site_id)
    if not site or location_id not in EXPLORATION_ALLOWED_LOCATION_IDS or site["location_id"] != location_id:
        raise GameActionError("CONTENT_NOT_FOUND", "探索点不在当前地点", 404)
    tracks = _tracks(connection, character["id"])
    reason = _restriction(site, tracks, character, state)
    if reason:
        raise GameActionError("ACTION_NOT_ALLOWED", reason, 409)
    return _terms(site_id, site, tracks)


def _terms(site_id, site, tracks):
    location_id = site["location_id"]
    rule = site.get("rule", EXPLORATION_RULES[location_id])
    encounter = site.get("first_encounter") if site_id not in tracks or tracks[site_id]["progress"] < 100 else None
    if encounter:
        rule = {**rule, "results": [site["victory"]]}
    terms = {
        "kind": "explore", "target_id": site_id, "location_id": location_id,
        "name": site["name"], "duration_seconds": site.get("duration_seconds", ADVENTURE_RULES["exploration_seconds"]),
        "step": site["step"], "minimum_level": site["minimum_level"], "risk": site["risk"],
        "unlocks": {key: value["name"] for key, value in EXPLORATION_SITES.items()
                    if value.get("requires") == site_id},
        "rule": rule,
        "items": {item["id"]: EXPLORATION_ITEM_REWARDS[location_id, item["id"]]
                  for item in rule["results"] if (location_id, item["id"]) in EXPLORATION_ITEM_REWARDS},
        "currency": {item["id"]: EXPLORATION_CURRENCY_REWARDS[location_id, item["id"]]
                     for item in rule["results"] if (location_id, item["id"]) in EXPLORATION_CURRENCY_REWARDS},
    }
    if encounter and encounter in BATTLE_ENCOUNTERS:
        terms["encounter"] = {"id": encounter, "rule": BATTLE_ENCOUNTERS[encounter]}
    terms["version"] = hashlib.sha256(json.dumps(terms, sort_keys=True).encode()).hexdigest()
    return terms


def site_options(connection, character, state):
    here = state["current_location_id"]
    if here not in EXPLORATION_ALLOWED_LOCATION_IDS:
        return []
    tracks = _tracks(connection, character["id"])
    result = []
    for key, site in EXPLORATION_SITES.items():
        if site["location_id"] != here:
            continue
        terms = _terms(key, site, tracks)
        reason = _restriction(site, tracks, character, state)
        possible = {ITEM_CATALOG[r["item_id"]]["name"] for r in terms["items"].values()}
        progress = tracks[key]["progress"] if key in tracks else 0
        result.append({
            "site_id": key, "name": terms["name"], "duration_seconds": terms["duration_seconds"],
            "preview_version": terms["version"], "available": not reason, "reason": reason,
            "progress": progress, "step": terms["step"], "risk": terms["risk"],
            "minimum_level": terms["minimum_level"], "drops": sorted(possible),
            "encounter": terms["encounter"]["rule"]["name"] if "encounter" in terms else None,
            "unlocks": list(terms["unlocks"].values()) if progress < 100 else [],
            "discovered": not site.get("requires") or key in tracks or not reason,
        })
    return result


def record_site(connection, character_id, terms, event_id):
    """Only a successful round reaches this function. Preserve the first completion forever."""
    site_id = terms["target_id"]
    now = utc_now()
    existing = connection.execute(
        "SELECT * FROM site_progress_events WHERE character_id = ? AND event_id = ?",
        (character_id, event_id),
    ).fetchone()
    if existing is not None:
        if existing["site_id"] != site_id:
            raise GameActionError("SITE_EVENT_CONFLICT", "该轮次已用于其他探索点", 409)
        before, after, first = existing["progress_before"], existing["progress_after"], bool(existing["first_completion"])
    else:
        tracks = _tracks(connection, character_id)
        before = tracks[site_id]["progress"] if site_id in tracks else 0
        after = min(100, before + terms["step"])
        first = before < 100 and after == 100
        first_event = tracks[site_id]["first_complete_event_id"] if before == 100 else event_id if first else None
        connection.execute("""
            INSERT INTO site_progress(character_id, site_id, discovered_at, progress, first_complete_event_id)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(character_id, site_id) DO UPDATE SET
                progress = excluded.progress, version = version + 1,
                first_complete_event_id = COALESCE(site_progress.first_complete_event_id, excluded.first_complete_event_id)
        """, (character_id, site_id, now, after, first_event))
        connection.execute("""
            INSERT INTO site_progress_events(character_id, event_id, site_id, progress_before, progress_after, first_completion)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (character_id, event_id, site_id, before, after, first))
        if first:
            for other in terms["unlocks"]:
                connection.execute("""
                    INSERT OR IGNORE INTO site_progress(character_id, site_id, discovered_at, progress)
                    VALUES (?, ?, ?, 0)
                """, (character_id, other, now))
    return {"site_id": site_id, "name": terms["name"], "before": before, "after": after,
            "first_completion": first, "unlocked": list(terms["unlocks"].values()) if first else []}
