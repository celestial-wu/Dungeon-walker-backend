"""Configurable adventure rules used by server-side actions."""

from __future__ import annotations


# Labels do not authorize grants, sales or use.
ITEM_CATALOG_VERSION = "river-1"
ITEM_CATALOG = {
    "old-coin": {"name": "旧铜币", "type": "材料"},
    "healing-potion": {"name": "治疗药水", "type": "消耗品"},
    "trail-ration": {"name": "旅途口粮", "type": "消耗品"},
    "silver-scrap": {"name": "银质碎片", "type": "材料"},
    "field-notes": {"name": "残页线索", "type": "任务物品"},
    "gauze": {"name": "净布", "type": "材料"},
    "blue-reed": {"name": "蓝芦", "type": "材料"},
    "reed-wrap": {"name": "蓝芦敷料", "type": "消耗品"},
}


ITEM_USE_RULES: dict[str, dict] = {"reed-wrap": {"heal_hp": 3}}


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


# The camp offers both free short rests and free long rests. Optional fees require a quote.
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
RESOURCE_RULES = {"field-aid": {"name": "野外急救", "maximum": 1, "refresh": "long"}}
CONDITION_RULES = {
    "reed-venom": {"name": "水芦毒素", "category": "毒素", "tick_on": "explore", "remaining": 2, "damage": 1},
    "marsh-fever": {"name": "沼泽寒热", "category": "疾病", "tick_on": "long", "remaining": 2, "damage": 0},
}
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
TRAVEL_VIA = {("camp", "tower"): ("river",)}

MAX_INJURIES = 3
ADVENTURE_RULES = {"max_rounds": 10, "offline_rounds": 3, "exploration_seconds": 20}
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

EXPLORATION_RULES["river"]["results"] = [
    {"id": "reed-bank", "type": "story", "message": "渡灯的倒影停在芦丛间。你沿水线记下灯桩的位置。",
     "weight": 1, "experience": 12, "damage": 0, "injuries": 0},
    {"id": "wet-stones", "type": "warning", "message": "石面湿滑。你采芦时擦伤了手，仍看清了对岸的灯光。",
     "weight": 1, "experience": 18, "damage": 2, "injuries": 1},
]
EXPLORATION_ALLOWED_LOCATION_IDS = set(EXPLORATION_RULES)
EXPLORATION_SITES = {
    "camp": {"name": "营地外沿", "location_id": "camp", "risk": "低", "step": 25, "minimum_level": 1},
    "lamp-shoal": {"name": "浅滩灯桩", "location_id": "river", "risk": "中", "step": 50, "minimum_level": 1},
    "old-ferry": {
        "name": "旧渡台", "location_id": "river", "risk": "高", "step": 100, "minimum_level": 1,
        "requires": "lamp-shoal", "duration_seconds": 30,
        "first_encounter": "reed-crab",
        "victory": {"id": "jetty-crab", "type": "reward", "message": "礁背蟹退入河底，你拾起它守护的银饰。",
                    "weight": 1, "experience": 36, "damage": 0, "injuries": 0},
        "rule": {"duration_minutes": 30, "advance_time": False, "results": [
            {"id": "jetty-cache", "type": "reward", "message": "你在渡台的旧木桩下起出一枚银质铆钉。",
             "weight": 1, "experience": 26, "damage": 0, "injuries": 0},
            {"id": "jetty-boards", "type": "warning", "message": "渡板突然断裂。你攀上旧船，找到了船舷的银饰。",
             "weight": 1, "experience": 32, "damage": 3, "injuries": 1, "effect_id": "reed-venom"},
        ]},
    },
    "tower": {"name": "北坡旧钟室", "location_id": "tower", "risk": "高", "step": 20, "minimum_level": 2},
    "harbor": {"name": "潮线集市", "location_id": "harbor", "risk": "低", "step": 25, "minimum_level": 1},
}
DEFAULT_SITES = {"camp": "camp", "river": "lamp-shoal", "tower": "tower", "harbor": "harbor"}

# (location_id, result_id) -> {"item_id": ..., "quantity": ...}.
EXPLORATION_ITEM_REWARDS: dict[tuple[str, str], dict] = {
    ("river", "reed-bank"): {"item_id": "blue-reed", "quantity": 1},
    ("river", "wet-stones"): {"item_id": "blue-reed", "quantity": 1},
    ("river", "jetty-cache"): {"item_id": "silver-scrap", "quantity": 2},
    ("river", "jetty-boards"): {"item_id": "silver-scrap", "quantity": 1},
    ("river", "jetty-crab"): {"item_id": "silver-scrap", "quantity": 3},
}

# (location_id, result_id) -> {"delta_copper": ...}.
# No live rewards until the economic rules have been confirmed.
EXPLORATION_CURRENCY_REWARDS: dict[tuple[str, str], dict] = {}

BANK_RULES = {
    "access_location_ids": {"camp"},
    "max_stacks": 8,
    "max_weight": 120,
}
MAIL_RULES = {"max_unclaimed": 50}

# All item references must exist in ITEM_CATALOG. Weights use one integer unit.
INITIAL_ASSETS: dict = {}
INVENTORY_RULES: dict = {"max_stacks": 20, "max_weight": 60, "legacy_weight": 1}
ITEM_WEIGHTS: dict[str, int] = {
    "old-coin": 1, "healing-potion": 2, "trail-ration": 2, "silver-scrap": 2, "field-notes": 1,
    "gauze": 1, "blue-reed": 1, "reed-wrap": 1,
}
EQUIPMENT_RULES: dict[str, dict] = {}
SHOP_OFFERS: dict[str, dict] = {
    "buy-gauze": {"location_ids": {"camp"}, "item_id": "gauze", "price_copper": 2,
                  "stock": 100, "limit_per_character": 5},
}
CRAFT_RECIPES: dict[str, dict] = {
    "wrap": {"location_ids": {"camp"}, "ingredients": {"gauze": 1, "blue-reed": 2},
             "output_id": "reed-wrap", "output_quantity": 1, "cost_copper": 2, "advance_time": False},
    # Renewable alternative after either the personal limit or global stock is exhausted.
    "weave-gauze": {"location_ids": {"camp"}, "ingredients": {"blue-reed": 2},
                    "output_id": "gauze", "output_quantity": 1, "cost_copper": 0, "advance_time": False},
}
INCOME_ACTIVITIES: dict[str, dict] = {
    "check-lamps": {"name": "巡查渡灯", "location_ids": {"camp"}, "skill_id": "perception",
                    "dc": 11, "reward_copper": 6, "advance_time": True, "duration_seconds": 15},
}
EXCHANGE_RATES: dict[str, int] = {}

QUEST_DEFINITIONS: dict[str, dict] = {
    "river-lantern": {
        "title": "重绘渡灯标记", "description": "从营地前往寇托斯河谷，探索两次，记录渡灯能照到的范围。回到任务页领取报酬。",
        "version": "v1", "location_id": "camp", "minimum_level": 1,
        "objectives": {"line-of-sight": {"location_id": "river", "required": 2}},
        "reward_copper": 10,
    },
}

# Group quest content stays disabled until task items and rewards are approved.
PARTY_QUEST_DEFINITIONS: dict[str, dict] = {}

# Server-created messages for a character's first adventure. No live gifts by default.
INITIAL_MAIL: dict[str, dict] = {
    "river-guide-v1": {
        "title": "向导来信 · 顺着灯光走",
        "body": "先在营地接取「重绘渡灯标记」。你可以巡查渡灯赚取铜币，也可以直接免费去河谷。每次在浅滩采到的蓝芦都能带回工坊。两份蓝芦和一份净布加上 2 铜币就能做成敷料。若净布售罄，可以用另外两份蓝芦自制。受伤时别忘了营地的免费休息。",
    },
}

# Reviewed system notices only. Each entry must explicitly select a location or None (global).
BOARD_NOTICES: dict[str, dict] = {
    "camp-guide": {
        "title": "向导手记 · 第一次出营", "location_id": "camp",
        "body": "出发前在任务页查看委托，去旅行页选择河谷。受伤后可回营免费休息，短休恢复生命，长休还能减轻一层伤势。",
        "published_at": "2026-12-01T00:00:00Z", "expires_at": None,
    },
    "river-trail": {
        "title": "渡灯路况 · 河岸湿滑", "location_id": "river",
        "body": "湿石会让人受伤。探索前留意生命和伤势，需要休整时从旅行页返回冒险者营地。",
        "published_at": "2026-12-01T00:00:00Z", "expires_at": None,
    },
}

# The stand-alone practice copy has no source round and grants no exploration rewards.
BATTLE_ENCOUNTERS: dict[str, dict] = {
    "reed-crab": {
        "ruleset": "basic-v1", "location_id": "river", "name": "礁背蟹",
        "hp": 7, "armor_class": 11, "attack_bonus": 2, "damage_die": 4,
        "damage_type": "钝击", "resistances": [],
        "player_ability": "str", "player_damage_die": 6, "player_damage_type": "钝击",
    },
}
