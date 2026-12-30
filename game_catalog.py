"""Configurable adventure rules used by server-side actions."""

from __future__ import annotations


# Preview labels only. These definitions do not authorize grants, sales or use.
ITEM_CATALOG_VERSION = "preview-1"
ITEM_CATALOG = {
    "old-coin": {"name": "旧铜币", "type": "材料"},
    "healing-potion": {"name": "治疗药水", "type": "消耗品"},
    "trail-ration": {"name": "旅途口粮", "type": "消耗品"},
    "silver-scrap": {"name": "银质碎片", "type": "材料"},
    "field-notes": {"name": "残页线索", "type": "任务物品"},
}


# Only explicitly configured items can restore HP. No live effects yet.
ITEM_USE_RULES: dict[str, dict] = {}


def item_heal_hp(item_id: str) -> int | None:
    """Use the same validated amount for the bag preview and settlement."""
    if not isinstance(ITEM_USE_RULES, dict):
        return None
    rule = ITEM_USE_RULES.get(item_id)
    if item_id not in ITEM_CATALOG or not isinstance(rule, dict) or set(rule) != {"heal_hp"}:
        return None
    amount = rule["heal_hp"]
    if type(amount) is not int or not 1 <= amount <= 2**53 - 1:
        return None
    return amount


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

# Exploration content is intentionally temporary until the product rules are confirmed.
MAX_INJURIES = 3
EXPLORATION_RULES = {
    location_id: {
        "duration_minutes": location["travel_minutes"],
        "advance_time": False,
        "results": [
            {
                "id": "quiet_search",
                "type": "story",
                "message": "你仔细搜查了周围，没有发现值得带走的东西。",
                "weight": 4,
                "experience": 10,
                "damage": 0,
                "injuries": 0,
            },
            {
                "id": "minor_hazard",
                "type": "warning",
                "message": "你避开了一个小陷阱，但仍受了些擦伤。",
                "weight": 2,
                "experience": 20,
                "damage": 2,
                "injuries": 1,
            },
            {
                "id": "useful_clue",
                "type": "rumor",
                "message": "你发现了新的线索，值得在日志中记下。",
                "weight": 1,
                "experience": 15,
                "damage": 0,
                "injuries": 0,
            },
        ],
    }
    for location_id, location in TRAVEL_LOCATIONS.items()
}

EXPLORATION_ALLOWED_LOCATION_IDS = set(EXPLORATION_RULES)

# (location_id, result_id) -> {"item_id": ..., "quantity": ...}.
# No live drops until the item sources and quantities have been confirmed.
EXPLORATION_ITEM_REWARDS: dict[tuple[str, str], dict] = {}

# (location_id, result_id) -> {"delta_copper": ...}.
# No live rewards until the economic rules have been confirmed.
EXPLORATION_CURRENCY_REWARDS: dict[tuple[str, str], dict] = {}

# Bank rules remain disabled until the access location and capacity are confirmed.
# Enable with both a non-empty access_location_ids set and a positive max_stacks.
BANK_RULES = {
    "access_location_ids": set(),
    "max_stacks": None,
}

# No new live economy content until the corresponding product rules are set.
# All item references must exist in ITEM_CATALOG. Weights use one integer unit.
INITIAL_ASSETS: dict = {}
INVENTORY_RULES: dict = {}
ITEM_WEIGHTS: dict[str, int] = {}
EQUIPMENT_RULES: dict[str, dict] = {}
SHOP_OFFERS: dict[str, dict] = {}
CRAFT_RECIPES: dict[str, dict] = {}
INCOME_ACTIVITIES: dict[str, dict] = {}
EXCHANGE_RATES: dict[str, int] = {}

# One-time exploration quests. Only test fixtures supply content until rules are approved.
QUEST_DEFINITIONS: dict[str, dict] = {}

# Group quest content stays disabled until task items and rewards are approved.
PARTY_QUEST_DEFINITIONS: dict[str, dict] = {}

# Server-created messages for a character's first adventure. No live gifts by default.
INITIAL_MAIL: dict[str, dict] = {}

# Reviewed system notices only. Each entry must explicitly select a location or None (global).
BOARD_NOTICES: dict[str, dict] = {}

# Single-opponent combat is opt-in. Only isolated fixtures define opponents and attacks.
BATTLE_ENCOUNTERS: dict[str, dict] = {}
