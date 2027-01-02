"""Opt-in test values. No application module imports these definitions."""

ITEM_CATALOG = {
    "test-mail": {"name": "测试链甲", "type": "护甲"},
    "test-shield": {"name": "测试盾牌", "type": "盾牌"},
}
EQUIPMENT_RULES = {
    "test-mail": {"slot_id": "armor", "armor_id": "chain_mail"},
    "test-shield": {"slot_id": "shield"},
}
INITIAL_ASSETS = {"copper": 125, "items": {"test-mail": 1, "test-shield": 1}}
SHOP_OFFERS = {
    "scrap": {
        "location_ids": {"camp"}, "item_id": "silver-scrap", "price_copper": 6, "discount_copper": 1,
        "stock": 5, "limit_per_character": 3,
    }
}
CRAFT_RECIPES = {
    "potion": {
        "location_ids": {"camp"}, "class_ids": {"fighter"}, "minimum_level": 1,
        "ingredients": {"silver-scrap": 2}, "cost_copper": 3, "advance_time": True,
        "output_id": "healing-potion", "output_quantity": 1,
    }
}
INCOME_ACTIVITIES = {
    "watch": {
        "name": "营地值守", "location_ids": {"camp"}, "skill_id": "perception",
        "dc": 12, "reward_copper": 8, "advance_time": True,
    }
}
EXCHANGE_RATES = {"gold": 100, "silver": 10}
BANK_RULES = {"access_location_ids": {"camp"}, "max_stacks": 5}
INVENTORY_RULES = {}
ITEM_WEIGHTS = {}
ITEM_USE_RULES = {"healing-potion": {"heal_hp": 3}}
