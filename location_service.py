"""Read-only, location-specific guidance using the same eligibility rules as actions."""

from __future__ import annotations

import logging

try:
    from .board_service import board_page
    from .economy_service import economy_services
    from .game_catalog import EXPLORATION_RULES, REST_ALLOWED_LOCATION_IDS, TRAVEL_LOCATIONS
    from .game_errors import GameActionError
    from .game_service import bank_is_accessible, travel_options
    from .quest_service import quest_list, quest_service_status
    from .reward_service import outstanding
except ImportError:
    from board_service import board_page
    from economy_service import economy_services
    from game_catalog import EXPLORATION_RULES, REST_ALLOWED_LOCATION_IDS, TRAVEL_LOCATIONS
    from game_errors import GameActionError
    from game_service import bank_is_accessible, travel_options
    from quest_service import quest_list, quest_service_status
    from reward_service import outstanding


def _access(locations, here):
    return {"status": "open" if here in locations else "elsewhere" if locations else "closed",
            "locations": sorted(locations)}


def location_guide(connection, character, state):
    here = state["current_location_id"]
    services = economy_services(connection, character, here)
    services["rest"] = _access(REST_ALLOWED_LOCATION_IDS, here)
    try:
        services["bank"] = _access([key for key in TRAVEL_LOCATIONS if bank_is_accessible(key)], here)
    except GameActionError:
        services["bank"] = {"status": "error"}
    quests = quest_list(connection, character, here)
    services["quests"] = quest_service_status(character, quests)
    notice = None
    try:
        notices = board_page(here, None, 1)["notices"]
        notice = notices[0] if notices else None
        services["board"] = {"status": "open" if notice else "empty"}
    except GameActionError:
        services["board"] = {"status": "error"}
    route = None
    try:
        routes = travel_options(here, state["time_of_day"])
        route = next((r for r in routes if r["destination_id"] == "camp"), None)
        services["travel"] = {"status": "open" if routes else "empty"}
    except GameActionError:
        logging.getLogger(__name__).warning("Cannot preview travel from %s", here)
        services["travel"] = {"status": "error"}
    events = EXPLORATION_RULES.get(here, {}).get("results", [])
    return {
        "services": services, "notice": notice, "return_route": route,
        "outstanding": outstanding(connection, character["id"]),
        "quests": [q for q in quests if q["status"] != "claimed"],
        "risk": {"damage": max((e.get("damage", 0) for e in events), default=0),
                 "injuries": max((e.get("injuries", 0) for e in events), default=0)},
    }
