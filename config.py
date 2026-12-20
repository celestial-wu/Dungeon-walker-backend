"""Shared paths, limits, and the enriched 2024 rule catalog."""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CATALOG_PATH = BASE_DIR / "rules" / "2024" / "catalog.json"
DEFAULT_DB_PATH = Path(r"D:\devtools\data\dungeon_walker.sqlite3")
ABILITY_KEYS = ("str", "dex", "con", "int", "wis", "cha")
ABILITY_NAMES = {"str": "力量", "dex": "敏捷", "con": "体质", "int": "智力", "wis": "感知", "cha": "魅力"}
MAX_CHARACTERS_PER_USER = 3


def load_catalog() -> dict:
    import json
    with CATALOG_PATH.open("r", encoding="utf-8") as file:
        return json.load(file)


CATALOG = load_catalog()
# The template's JSON encoder sorts object keys. Preserve the PHB chapter order.
CATALOG["species_order"] = list(CATALOG["species"])
for species in CATALOG["species"].values():
    if species.get("skill_options") == "all":
        species["skill_options"] = list(CATALOG["skills"])
    if species.get("extra_origin_feat"):
        # Magic Initiate is selected with its spell list.
        species["feat_options"] = [key for key in CATALOG["feats"] if key != "magic_initiate"]

SKILL_NAMES = {
    "acrobatics": "特技", "animal_handling": "驯兽", "arcana": "奥秘", "athletics": "运动",
    "deception": "欺瞒", "history": "历史", "insight": "洞悉", "intimidation": "威吓",
    "investigation": "调查", "medicine": "医疗", "nature": "自然", "perception": "察觉",
    "performance": "表演", "persuasion": "游说", "religion": "宗教", "sleight_of_hand": "巧手",
    "stealth": "隐匿", "survival": "求生",
}
LANGUAGES = {
    "common": "通用语", "dwarvish": "矮人语", "elvish": "精灵语", "giant": "巨人语",
    "gnomish": "侏儒语", "goblin": "地精语", "halfling": "半身人语", "orc": "兽人语",
    "draconic": "龙语", "druidic": "德鲁伊语", "thieves_cant": "盗贼黑话",
}
STANDARD_LANGUAGE_IDS = {
    "common", "common_sign", "draconic", "dwarvish", "elvish", "giant",
    "gnomish", "goblin", "halfling", "orc",
}
EQUIPMENT = {
    "unarmored": {"name": "无护甲", "base_ac": 10, "dex_cap": None, "category": "none"},
    "leather": {"name": "皮甲", "base_ac": 11, "dex_cap": None, "category": "light"},
    "chain_shirt": {"name": "链甲衫", "base_ac": 13, "dex_cap": 2, "category": "medium"},
    "scale_mail": {"name": "鳞甲", "base_ac": 14, "dex_cap": 2, "category": "medium"},
    "chain_mail": {"name": "链甲", "base_ac": 16, "dex_cap": 0, "category": "heavy"},
}
ARMOR_TRAINING = {
    "barbarian": {"light", "medium"}, "bard": {"light"},
    "cleric": {"light", "medium"}, "druid": {"light"},
    "fighter": {"light", "medium", "heavy"}, "monk": set(),
    "paladin": {"light", "medium", "heavy"}, "ranger": {"light", "medium"},
    "rogue": {"light"}, "sorcerer": set(), "warlock": {"light"}, "wizard": set(),
}
SHIELD_TRAINING = {"barbarian", "cleric", "druid", "fighter", "paladin", "ranger"}

CATALOG.setdefault("skill_names", SKILL_NAMES)
CATALOG.setdefault("languages", LANGUAGES)
CATALOG.setdefault("standard_languages", sorted(STANDARD_LANGUAGE_IDS))
STANDARD_LANGUAGE_IDS = set(CATALOG["standard_languages"])
CATALOG.setdefault("equipment", EQUIPMENT)
for class_id, class_data in CATALOG["classes"].items():
    class_data.setdefault("armor_training", sorted(ARMOR_TRAINING.get(class_id, set())))
    class_data.setdefault("shield_training", class_id in SHIELD_TRAINING)
