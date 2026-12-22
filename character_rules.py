"""Server-side validation and derived-stat calculations for characters."""

from __future__ import annotations

import math
from typing import Any

try:
    from .config import ABILITY_KEYS, ABILITY_NAMES, CATALOG, STANDARD_LANGUAGE_IDS
    from .effects import collect_effects
    from .progression import MAX_CHARACTER_LEVEL
except ImportError:
    from config import ABILITY_KEYS, ABILITY_NAMES, CATALOG, STANDARD_LANGUAGE_IDS
    from effects import collect_effects
    from progression import MAX_CHARACTER_LEVEL


def ability_modifier(score: int) -> int:
    return math.floor((score - 10) / 2)


def proficiency_bonus(level: int) -> int:
    return 2 + ((level - 1) // 4)


def validate_ability_generation(generation: Any, errors: list[dict[str, str]]) -> tuple[dict[str, int], dict[str, Any]]:
    if not isinstance(generation, dict):
        errors.append({"field": "ability_generation", "message": "必须提供属性生成对象"})
        return {}, {}
    method = generation.get("method")
    if not isinstance(method, str) or method not in {"standard_array", "point_buy", "rolled"}:
        errors.append({"field": "ability_generation.method", "message": "必须是 standard_array、point_buy 或 rolled"})
    raw_scores = generation.get("scores")
    if not isinstance(raw_scores, dict):
        errors.append({"field": "ability_generation.scores", "message": "必须提供六项属性分数"})
        return {}, {"method": method, "scores": {}}
    scores: dict[str, int] = {}
    for key in ABILITY_KEYS:
        value = raw_scores.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            errors.append({"field": f"ability_generation.scores.{key}", "message": "必须是整数"})
        else:
            scores[key] = value
    if set(scores) != set(ABILITY_KEYS):
        errors.append({"field": "ability_generation.scores", "message": "必须包含 str、dex、con、int、wis、cha"})
    if method == "standard_array" and len(scores) == 6 and sorted(scores.values()) != [8, 10, 12, 13, 14, 15]:
        errors.append({"field": "ability_generation.scores", "message": "标准数组必须是 15、14、13、12、10、8"})
    if method == "point_buy" and len(scores) == 6:
        costs = {8: 0, 9: 1, 10: 2, 11: 3, 12: 4, 13: 5, 14: 7, 15: 9}
        if any(score not in costs for score in scores.values()):
            errors.append({"field": "ability_generation.scores", "message": "购点属性必须在 8 到 15 之间"})
        elif sum(costs[score] for score in scores.values()) != 27:
            errors.append({"field": "ability_generation.scores", "message": "27 点购点必须正好花费 27 点"})
    if method == "rolled" and len(scores) == 6:
        if any(score < 3 or score > 18 for score in scores.values()):
            errors.append({"field": "ability_generation.scores", "message": "掷骰结果必须在 3 到 18 之间"})
        rolls = generation.get("rolls")
        if not isinstance(rolls, dict) or set(rolls) != set(ABILITY_KEYS):
            errors.append({"field": "ability_generation.rolls", "message": "掷骰法必须为六项属性各提供四枚骰子"})
        else:
            for key, dice in rolls.items():
                if not isinstance(dice, list) or len(dice) != 4 or any(isinstance(die, bool) or not isinstance(die, int) or die < 1 or die > 6 for die in dice):
                    errors.append({"field": f"ability_generation.rolls.{key}", "message": "每项必须是 4 个 1 到 6 的骰子"})
                elif key in scores and sum(sorted(dice, reverse=True)[:3]) != scores[key]:
                    errors.append({"field": f"ability_generation.rolls.{key}", "message": "分数必须等于 4d6 去掉最低骰后的结果"})
    snapshot: dict[str, Any] = {"method": method, "scores": scores}
    if generation.get("rolls") is not None:
        snapshot["rolls"] = generation["rolls"]
    return scores, snapshot


def validate_background_boosts(background: dict[str, Any], raw: Any, errors: list[dict[str, str]]) -> dict[str, int]:
    if not isinstance(raw, dict):
        errors.append({"field": "background_boosts", "message": "必须提供背景属性提升"})
        return {}
    if set(raw) != set(ABILITY_KEYS):
        errors.append({"field": "background_boosts", "message": "必须包含六项属性"})
    boosts: dict[str, int] = {}
    for key in ABILITY_KEYS:
        value = raw.get(key, 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            errors.append({"field": f"background_boosts.{key}", "message": "必须是非负整数"})
        else:
            boosts[key] = value
    allowed = set(background.get("ability_options", []))
    if any(value and key not in allowed for key, value in boosts.items()):
        errors.append({"field": "background_boosts", "message": f"背景只能提升：{','.join(sorted(allowed))}"})
    nonzero = sorted(value for value in boosts.values() if value)
    if nonzero not in ([1, 1, 1], [1, 2]):
        errors.append({"field": "background_boosts", "message": "背景提升必须是 +2/+1 或三个 +1"})
    return {key: boosts.get(key, 0) for key in ABILITY_KEYS}


def validate_choices(payload: dict[str, Any], class_data: dict[str, Any], background_data: dict[str, Any], species_data: dict[str, Any], errors: list[dict[str, str]]) -> tuple[list[str], list[str], list[str], str, str | None]:
    choices = payload.get("choices", {})
    if not isinstance(choices, dict):
        errors.append({"field": "choices", "message": "必须是对象"})
        choices = {}
    class_skills = choices.get("class_skill_ids", [])
    if not isinstance(class_skills, list):
        errors.append({"field": "choices.class_skill_ids", "message": "必须是数组"})
        class_skills = []
    if len(class_skills) != class_data["skill_choices"]:
        errors.append({"field": "choices.class_skill_ids", "message": f"职业必须选择 {class_data['skill_choices']} 项技能"})
    if any(not isinstance(skill, str) for skill in class_skills):
        errors.append({"field": "choices.class_skill_ids", "message": "技能 ID 必须是字符串"})
        class_skills = [skill for skill in class_skills if isinstance(skill, str)]
    if len(set(class_skills)) != len(class_skills):
        errors.append({"field": "choices.class_skill_ids", "message": "职业技能不能重复"})
    invalid = sorted(set(class_skills) - set(class_data["skill_options"]))
    if invalid:
        errors.append({"field": "choices.class_skill_ids", "message": f"技能不属于该职业可选列表：{','.join(invalid)}"})
    background_skill_overlap = sorted(set(class_skills) & set(background_data["skills"]))
    if background_skill_overlap:
        errors.append({"field": "choices.class_skill_ids", "message": f"这些技能已由背景获得，不能重复选择：{','.join(background_skill_overlap)}"})
    languages = choices.get("languages", [])
    if not isinstance(languages, list):
        errors.append({"field": "choices.languages", "message": "必须是数组"})
        languages = []
    if "common" not in languages:
        errors.append({"field": "choices.languages", "message": "必须会通用语 common"})
    if any(not isinstance(language, str) for language in languages):
        errors.append({"field": "choices.languages", "message": "语言 ID 必须是字符串"})
        languages = [language for language in languages if isinstance(language, str)]
    if len(set(languages)) != len(languages):
        errors.append({"field": "choices.languages", "message": "语言不能重复"})
    if len(languages) != 3 or "common" not in languages:
        errors.append({"field": "choices.languages", "message": "首期请选择通用语和另外两门语言"})
    invalid_languages = sorted(set(languages) - STANDARD_LANGUAGE_IDS)
    if invalid_languages:
        errors.append({"field": "choices.languages", "message": f"只能从标准语言中选择：{','.join(invalid_languages)}"})
    feat_id = choices.get("origin_feat_id")
    if feat_id is not None and feat_id != background_data["origin_feat_id"]:
        errors.append({"field": "choices.origin_feat_id", "message": f"背景自动专长必须是 {background_data['origin_feat_id']}"})
    background_tool_id = choices.get("background_tool_id")
    tool_choice = background_data.get("tool_choice")
    if tool_choice:
        allowed_tools = {option["id"] for option in tool_choice.get("options", [])}
        if not isinstance(background_tool_id, str) or background_tool_id not in allowed_tools:
            errors.append({"field": "choices.background_tool_id", "message": f"背景必须为{tool_choice['name']}选择一项"})
    elif background_tool_id not in (None, ""):
        errors.append({"field": "choices.background_tool_id", "message": "该背景没有工具熟练选项"})
        background_tool_id = None
    else:
        background_tool_id = None
    return list(class_skills), list(background_data["skills"]), list(languages), background_data["origin_feat_id"], background_tool_id


def validate_class_feature_selections(choices: Any, class_data: dict[str, Any], proficient_skills: list[str], errors: list[dict[str, str]], *, partial=False) -> dict[str, Any]:
    raw = choices.get("class_feature_selections", {}) if isinstance(choices, dict) else {}
    if not isinstance(raw, dict):
        errors.append({"field": "choices.class_feature_selections", "message": "必须是对象"})
        return {}
    definitions = class_data.get("level_1_choices", [])
    definition_ids = {item["id"] for item in definitions}
    unknown = sorted(set(raw) - definition_ids)
    if unknown:
        errors.append({"field": "choices.class_feature_selections", "message": f"该职业没有这些 1 级特性选项：{','.join(unknown)}"})
    selected: dict[str, Any] = {}
    for definition in definitions:
        choice_id = definition["id"]
        value = raw.get(choice_id)
        if partial and value is None:
            continue
        if definition.get("type") == "skills":
            valid_values = value if isinstance(value, list) else []
            if partial:
                valid_values = [skill for skill in valid_values if skill in proficient_skills]
            count = definition["count"]
            if (not isinstance(value, list) or len(valid_values) > count or (not partial and len(valid_values) != count)
                    or any(not isinstance(skill, str) for skill in valid_values)
                    or len(set(valid_values)) != len(valid_values) or any(skill not in proficient_skills for skill in valid_values)):
                errors.append({"field": f"choices.class_feature_selections.{choice_id}", "message": f"{definition['name']} 必须从已熟练技能中选择 {definition.get('count')} 项且不能重复"})
            else:
                selected[choice_id] = valid_values
        else:
            allowed = {option["id"] for option in definition.get("options", [])}
            if not isinstance(value, str) or value not in allowed:
                errors.append({"field": f"choices.class_feature_selections.{choice_id}", "message": f"{definition['name']} 必须选择一个有效选项"})
            else:
                selected[choice_id] = value
    return selected


def resolve_species(payload: dict[str, Any], species: dict[str, Any], trained: list[str],
                    background_feat: str | None, errors: list[dict[str, str]], *, partial=False) -> dict[str, Any]:
    """Resolve only level-one benefits, leaving the catalog and future features untouched."""
    choices = payload.get("choices", {})
    if not isinstance(choices, dict):
        return {}
    selected = choices.get("species", {})
    if not isinstance(selected, dict):
        errors.append({"field": "choices.species", "message": "族裔选择必须是对象"})
        return {}
    lineage_id = payload.get("lineage_id")
    lineages = species.get("lineages", [])
    lineage = next((item for item in lineages if item["id"] == lineage_id), {})
    if lineages and not lineage and not (partial and lineage_id is None):
        errors.append({"field": "lineage_id", "message": f"请选择有效的{species['lineage_label']}"})
    elif not lineages and lineage_id is not None:
        errors.append({"field": "lineage_id", "message": "该族裔没有血系或先祖选项"})

    options = {
        "size": (species.get("size_options"), "体型"),
        "spellcasting_ability": (species.get("spellcasting_options"), "族裔施法属性"),
        "skill_id": (species.get("skill_options"), "族裔技能"),
        "origin_feat_id": (species.get("feat_options"), "额外起源专长"),
    }
    if set(selected) - options.keys():
        errors.append({"field": "choices.species", "message": "包含未知族裔选项"})
    for key, (allowed, label) in options.items():
        if (not allowed or partial) and key not in selected:
            continue
        # Pre-existing clients created humans without a species choices object.
        if payload["species_id"] == "human" and "species" not in choices:
            continue
        if not allowed or selected.get(key) not in allowed:
            errors.append({"field": f"choices.species.{key}", "message": f"请选择有效的{label}"})
    if selected.get("skill_id") in trained:
        errors.append({"field": "choices.species.skill_id", "message": "族裔技能不能与职业或背景技能重复"})
    if background_feat and selected.get("origin_feat_id") == background_feat and background_feat != "skilled":
        errors.append({"field": "choices.species.origin_feat_id", "message": "该起源专长已由背景提供，不能重复选择"})
    if errors:
        return {}

    result = {
        "size": species["size"], "speed": lineage.get("speed", species["speed"]),
        "traits": species["traits"], "darkvision": lineage.get("darkvision", species.get("darkvision", 0)),
        "resistances": lineage.get("resistances", species.get("resistances", [])),
        "cantrips": species.get("cantrips", []) + lineage.get("cantrips", []),
        "prepared_spells": lineage.get("prepared_spells", []),
        **selected,
    }
    if lineage:
        result["lineage_id"] = lineage["id"]
        result["lineage_name"] = lineage["name"]
    if "damage_type" in lineage:
        result["resistances"] = [lineage["damage_type"]]
        result["breath_damage_type"] = lineage["damage_type"]
    if "spellcasting_ability" in species:
        result["spellcasting_ability"] = species["spellcasting_ability"]
    return result


def calculate_derived(
    level: int, scores: dict[str, int], class_id: str, class_data: dict[str, Any],
    class_skills: list[str], background_skills: list[str], species_data: dict[str, Any],
    languages: list[str], equipment: dict[str, Any], class_feature_selections: dict[str, Any] | None = None,
    species_stats: dict[str, Any] | None = None, *, background: dict | None = None,
    tool_id: str | None = None, active_spells: tuple[str, ...] = (),
) -> dict[str, Any]:
    modifiers = {key: ability_modifier(scores[key]) for key in ABILITY_KEYS}
    proficiency = proficiency_bonus(level)
    class_feature_selections = class_feature_selections or {}
    if species_stats is None:
        species_stats = {key: species_data[key] for key in (
            "size", "speed", "traits", "resistances", "darkvision", "cantrips", "spellcasting_ability"
        ) if key in species_data}
    else:
        species_stats = dict(species_stats)
    effects = collect_effects(
        level=level, modifiers=modifiers, proficiency=proficiency, class_data=class_data,
        selections=class_feature_selections, species_data=species_data, species_stats=species_stats,
        class_skills=class_skills, background_skills=background_skills, languages=languages,
        equipment=equipment, background=background or {}, tool_id=tool_id, active_spells=active_spells,
    )
    grants, bonuses = effects.grants, effects.bonuses
    speed = species_stats.get("speed", 0) + bonuses["speed"]
    if "breath_damage_type" in species_stats:
        species_stats["breath_save_dc"] = 8 + proficiency + modifiers["con"]
    if "spellcasting_ability" in species_stats:
        bonus = proficiency + modifiers[species_stats["spellcasting_ability"]]
        species_stats.update(spell_save_dc=8 + bonus, spell_attack_bonus=bonus)
    skill_proficiencies = sorted(grants["skill_proficiencies"])
    expertise_skills = set(grants["expertise_skills"]).intersection(skill_proficiencies)
    skill_values: dict[str, int] = {}
    skill_traces = {}
    for skill_id, ability_name in CATALOG["skills"].items():
        ability_key = next(key for key, name in ABILITY_NAMES.items() if name == ability_name)
        trained = skill_id in skill_proficiencies
        multiplier = 2 if skill_id in expertise_skills else int(trained)
        skill_values[skill_id] = modifiers[ability_key] + proficiency * multiplier + bonuses[f"skill.{skill_id}"]
        if multiplier == 2 or bonuses[f"skill.{skill_id}"]:
            base = f"{ability_name}调整值 {modifiers[ability_key]}"
            if trained:
                base += f" + 熟练加值 {proficiency} × {multiplier}"
            skill_traces[skill_id] = {"name": CATALOG["skill_names"][skill_id], "formula": effects.trace(f"skill.{skill_id}", base)}
    saving_throws = {key: modifiers[key] + (proficiency if key in class_data.get("saving_throws", []) else 0) for key in ABILITY_KEYS}
    constitution = modifiers["con"]
    hit_die = class_data.get("hit_die")
    if hit_die:
        first_level_hp = max(1, hit_die + constitution)
        later_level_hp = max(1, hit_die // 2 + 1 + constitution)
        hp = first_level_hp + (level - 1) * later_level_hp + bonuses["hp"]
    else:
        hp = None
    armor_id = equipment["armor_id"]
    armor = CATALOG["equipment"][armor_id]
    trace = {
        "armor_class": effects.trace("ac", effects.ac_trace),
        "initiative": effects.trace("initiative", f"敏捷调整值 {modifiers['dex']}"),
        "passive_perception": f"10 + 察觉技能加值 {skill_values['perception']}",
        "speed": effects.trace("speed", f"基础速度 {species_stats.get('speed', 0)} 尺"),
        "skills": skill_traces,
    }
    if hit_die:
        hp_formula = f"{class_data['name']} d{hit_die} 最大值 {hit_die} + 体质调整值 {constitution}"
        if level > 1:
            hp_formula += f" + 后续 {level - 1} 级固定值 {later_level_hp} × {level - 1}"
        trace["hit_points"] = effects.trace("hp", hp_formula)
    derived: dict[str, Any] = {
        "proficiency_bonus": proficiency,
        "ability_modifiers": modifiers,
        "hit_points": {"maximum": hp, "current": hp, "temporary": 0, "hit_die": f"d{hit_die}" if hit_die else None},
        "armor_class": effects.ac,
        "initiative": modifiers["dex"] + bonuses["initiative"],
        "passive_perception": 10 + skill_values["perception"],
        "saving_throws": saving_throws,
        "skills": skill_values,
        "skill_proficiencies": skill_proficiencies,
        "expertise_skills": sorted(expertise_skills),
        "languages": grants["languages"],
        "tool_proficiencies": sorted(grants["tool_proficiencies"]),
        "armor_training": grants["armor_training"],
        "shield_training": class_data.get("shield_training", False),
        "weapon_training": grants["weapon_training"],
        "resistances": grants["resistances"],
        "senses": effects.senses,
        "speed": speed,
        "equipment": {"armor_id": armor_id, "armor_name": armor["name"], "shield": equipment["shield"]},
        "species": species_stats,
        "calculation_trace": trace,
        "applied_effects": effects.records,
    }
    spellcasting = class_data.get("spellcasting_ability")
    if spellcasting:
        attack = proficiency + modifiers[spellcasting]
        derived["spellcasting"] = {
            "ability": spellcasting, "spell_save_dc": 8 + attack, "spell_attack_bonus": attack,
            "cantrips": [], "prepared_spells": grants["prepared_spells"],
            "extra_cantrips": bonuses["extra_cantrips"], "at_will_self": grants["at_will_self"],
        }
    return derived


def recalculate_stats(character: dict, *, equipment: dict | None = None, active_spells=()) -> dict:
    """Evaluate a saved character against the current catalog, without writing.

    Equipment and already-active spells come from the game, never a creation request.
    Always start with the original choices so removing an effect reverses its benefits.
    """
    if (type(character.get("level")) is not int or not 1 <= character["level"] <= MAX_CHARACTER_LEVEL
            or character["rule_set"] != "2024"):
        raise ValueError(f"当前仅支持重算 2024 规则的 1 到 {MAX_CHARACTER_LEVEL} 级角色")
    cls = CATALOG["classes"][character["class_id"]]
    bg = CATALOG["backgrounds"][character["background_id"]]
    species = CATALOG["species"][character["species_id"]]
    choices = character["choices"]
    skills = choices["class_skill_ids"]
    errors = []
    stats = resolve_species(character, species, skills + bg["skills"], bg["origin_feat_id"], errors)
    if errors:
        raise ValueError(errors)
    derived = calculate_derived(
        character["level"], character["final_ability_scores"], character["class_id"], cls,
        skills, bg["skills"], species, choices["languages"],
        equipment if equipment is not None else choices["equipment"],
        choices["class_feature_selections"], stats, background=bg,
        tool_id=choices.get("background_tool_id"), active_spells=active_spells,
    )
    previous = character["derived"]["hit_points"]
    hp = derived["hit_points"]
    hp["current"] = min(previous["current"], hp["maximum"])
    hp["temporary"] = previous["temporary"]
    return derived


def preview_character(payload: Any) -> tuple[dict | None, list]:
    """Accept an incomplete draft. Never create a character or accept client effects."""
    errors = []
    if not isinstance(payload, dict) or not isinstance(payload.get("choices", {}), dict):
        return None, [{"field": "body", "message": "预览输入必须是对象"}]
    choices = payload.get("choices", {})
    generation = payload.get("ability_generation", {})
    base = generation.get("scores", {}) if isinstance(generation, dict) else None
    boosts = payload.get("background_boosts", {})
    if not isinstance(base, dict) or not isinstance(boosts, dict):
        return None, [{"field": "ability_generation", "message": "属性必须是对象"}]
    scores = {}
    for key in ABILITY_KEYS:
        value, boost = base.get(key, 10), boosts.get(key, 0)
        if type(value) is not int or not 0 <= value <= 18 or type(boost) is not int or not 0 <= boost <= 2:
            return None, [{"field": key, "message": "属性值无效"}]
        scores[key] = (value or 10) + boost

    def lookup(group, field):
        key = payload.get(field)
        if key in ("", None):
            return {}
        if not isinstance(key, str) or key not in CATALOG[group]:
            errors.append({"field": field, "message": "未知选项"})
            return {}
        return CATALOG[group][key]

    cls = lookup("classes", "class_id")
    bg = lookup("backgrounds", "background_id")
    species = lookup("species", "species_id")
    skills, languages = choices.get("class_skill_ids", []), choices.get("languages", ["common"])
    if (not isinstance(skills, list) or len(skills) > cls.get("skill_choices", 0)
            or any(skill not in cls.get("skill_options", []) for skill in skills)):
        return None, [{"field": "choices.class_skill_ids", "message": "职业技能无效"}]
    if (not isinstance(languages, list) or len(languages) > 3
            or any(not isinstance(key, str) or key not in STANDARD_LANGUAGE_IDS for key in languages)):
        return None, [{"field": "choices.languages", "message": "语言无效"}]
    trained = skills + bg.get("skills", [])
    stats = resolve_species(payload, species, trained, bg.get("origin_feat_id"), errors, partial=True) if species else {}
    if "skill_id" in stats:
        trained.append(stats["skill_id"])
    selections = validate_class_feature_selections(choices, cls, trained, errors, partial=True)
    tool = choices.get("background_tool_id")
    if tool and tool not in [item["id"] for item in bg.get("tool_choice", {}).get("options", [])]:
        errors.append({"field": "choices.background_tool_id", "message": "工具无效"})
    if errors:
        return None, errors
    return calculate_derived(
        1, scores, payload.get("class_id"), cls, skills, bg.get("skills", []), species, languages,
        {"armor_id": "unarmored", "shield": False}, selections, stats, background=bg, tool_id=tool,
    ), []


def validate_and_build(payload: Any) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    errors: list[dict[str, str]] = []
    if not isinstance(payload, dict):
        return None, [{"field": "body", "message": "请求体必须是 JSON 对象"}]
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 50:
        errors.append({"field": "name", "message": "角色名不能为空且不能超过 50 个字符"})
    rule_set = payload.get("rule_set", "2024")
    if rule_set != "2024":
        errors.append({"field": "rule_set", "message": "当前只支持 2024 规则"})
    level = payload.get("level", 1)
    if isinstance(level, bool) or not isinstance(level, int) or level != 1:
        errors.append({"field": "level", "message": "创建接口当前只支持 1 级角色"})
    owner_id = payload.get("owner_id", "local")
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 100:
        errors.append({"field": "owner_id", "message": "owner_id 必须是非空字符串"})
    species_id = payload.get("species_id")
    class_id = payload.get("class_id")
    background_id = payload.get("background_id")
    species_data = CATALOG["species"].get(species_id) if isinstance(species_id, str) else None
    class_data = CATALOG["classes"].get(class_id) if isinstance(class_id, str) else None
    background_data = CATALOG["backgrounds"].get(background_id) if isinstance(background_id, str) else None
    if not species_data:
        errors.append({"field": "species_id", "message": "未知的 species_id"})
    if not class_data:
        errors.append({"field": "class_id", "message": "未知的 class_id"})
    if not background_data:
        errors.append({"field": "background_id", "message": "未知的 background_id"})
    lineage_id = payload.get("lineage_id")
    subclass_id = payload.get("subclass_id")
    if subclass_id is not None:
        errors.append({"field": "subclass_id", "message": "当前不支持子职业选择"})
    details = payload.get("details", {})
    if not isinstance(details, dict):
        errors.append({"field": "details", "message": "必须是对象"})
        details = {}
    base_scores, generation_snapshot = validate_ability_generation(payload.get("ability_generation"), errors)
    background_boosts = validate_background_boosts(background_data or {}, payload.get("background_boosts"), errors)
    final_scores = {key: base_scores.get(key, 0) + background_boosts.get(key, 0) for key in ABILITY_KEYS}
    if all(key in base_scores for key in ABILITY_KEYS) and any(score > 20 for score in final_scores.values()):
        errors.append({"field": "background_boosts", "message": "最终属性不能超过 20"})
    class_skills: list[str] = []
    background_skills: list[str] = []
    languages: list[str] = []
    feat_id = None
    background_tool_id: str | None = None
    class_feature_selections: dict[str, Any] = {}
    if class_data and background_data and species_data:
        class_skills, background_skills, languages, feat_id, background_tool_id = validate_choices(payload, class_data, background_data, species_data, errors)
        raw_choices = payload.get("choices", {})
        species_stats = resolve_species(payload, species_data, class_skills + background_skills, feat_id, errors)
        species_skills = [species_stats["skill_id"]] if "skill_id" in species_stats else []
        class_feature_selections = validate_class_feature_selections(raw_choices, class_data, class_skills + background_skills + species_skills, errors)
        rogue_language = class_feature_selections.get("rogue_language")
        if rogue_language and rogue_language in languages:
            errors.append({"field": "choices.class_feature_selections.rogue_language", "message": "游荡者额外语言不能与已选择的语言重复"})
    if errors:
        return None, errors
    equipment = payload.get("equipment", {})
    if not isinstance(equipment, dict):
        errors.append({"field": "equipment", "message": "equipment 必须是对象"})
        equipment = {}
    armor_id = equipment.get("armor_id", "unarmored")
    shield = equipment.get("shield", False)
    allowed_equipment_keys = {"armor_id", "shield"}
    if set(equipment) - allowed_equipment_keys:
        errors.append({"field": "equipment", "message": "只能提交 armor_id 和 shield，AC 由服务端计算"})
    if not isinstance(armor_id, str) or armor_id not in CATALOG["equipment"]:
        errors.append({"field": "equipment.armor_id", "message": "未知护甲"})
        armor_id = "unarmored"
    if not isinstance(shield, bool):
        errors.append({"field": "equipment.shield", "message": "必须是布尔值"})
        shield = False
    if armor_id != "unarmored" or shield:
        errors.append({"field": "equipment", "message": "创建角色时不发放护甲或盾牌；进入游戏后再获得装备"})
    raw_choices = payload.get("choices", {})
    choice_equipment = raw_choices.get("equipment", {}) if isinstance(raw_choices, dict) else {}
    if choice_equipment:
        if not isinstance(choice_equipment, dict) or set(choice_equipment) - allowed_equipment_keys or choice_equipment.get("armor_id", "unarmored") != "unarmored" or choice_equipment.get("shield", False) is not False:
            errors.append({"field": "choices.equipment", "message": "创建角色时不发放护甲或盾牌；进入游戏后再获得装备"})
    equipment = {"armor_id": armor_id, "shield": shield}
    if errors:
        return None, errors
    derived = calculate_derived(
        level, final_scores, class_id, class_data, class_skills, background_skills,
        species_data, languages, equipment, class_feature_selections, species_stats,
        background=background_data, tool_id=background_tool_id,
    )
    choices = {"class_skill_ids": class_skills, "languages": languages}
    if "species" in raw_choices:
        choices["species"] = raw_choices["species"]
    choices["origin_feat_id"] = feat_id
    if background_tool_id:
        choices["background_tool_id"] = background_tool_id
    choices["class_feature_selections"] = class_feature_selections
    choices["equipment"] = equipment
    rules_snapshot = {"rule_set": "2024", "species": species_data, "class": class_data, "background": background_data, "feat": {"id": feat_id, "name": CATALOG["feats"].get(feat_id)}, "equipment": {"id": equipment["armor_id"], "definition": CATALOG["equipment"][equipment["armor_id"]], "shield": equipment["shield"]}}
    rules_snapshot["feat_effects"] = {
        key: CATALOG["feat_effects"].get(key, [])
        for key in (feat_id, species_stats.get("origin_feat_id")) if key
    }
    result = {
        "owner_id": owner_id.strip(), "name": name.strip(), "rule_set": rule_set, "level": level,
        "species_id": species_id, "lineage_id": lineage_id, "class_id": class_id,
        "subclass_id": payload.get("subclass_id"), "background_id": background_id,
        "base_ability_scores": generation_snapshot, "final_ability_scores": final_scores,
        "background_boosts": background_boosts, "choices": choices, "derived": derived,
        "rules_snapshot": rules_snapshot,
        "details": details,
    }
    return result, []


