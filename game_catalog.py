"""Configurable adventure rules used by server-side actions."""

from __future__ import annotations


# These values follow the current browser demo until product rules are confirmed.
REST_RULES = {
    "short": {
        "heal_fraction": 0.25,
        "heal_minimum": 1,
        "reduce_injuries": 0,
        "advance_time": False,
    },
    "long": {
        "heal_fraction": 1.0,
        "heal_minimum": 0,
        "reduce_injuries": 1,
        "advance_time": True,
    },
}

REST_ALLOWED_LOCATION_IDS = {"camp"}
TIME_OF_DAY_NEXT = {"day": "night", "night": "day"}

TRAVEL_LOCATIONS = {
    "camp": {"name": "冒险者营地", "region": "寇托斯山脉", "minimum_level": 1, "travel_minutes": 10},
    "river": {"name": "寇托斯河谷", "region": "寇托斯山脉", "minimum_level": 1, "travel_minutes": 30},
    "tower": {"name": "山脊断塔", "region": "寇托斯山脉", "minimum_level": 2, "travel_minutes": 60},
    "harbor": {"name": "艾巴萨罗姆港区", "region": "艾巴萨罗姆", "minimum_level": 1, "travel_minutes": 45},
}

TRAVEL_ROUTES = {
    location_id: set(TRAVEL_LOCATIONS) - {location_id}
    for location_id in TRAVEL_LOCATIONS
}

TRAVEL_RULES = {
    "cost_copper": 0,
    "advance_time": True,
}
