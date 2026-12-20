"""Resolve catalog effects against one immutable set of character inputs.

Collect grants before testing equipment training. Choose exactly one base AC
formula, then add independent bonuses. Never execute expressions from JSON.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

try:
    from .config import ABILITY_NAMES, CATALOG
except ImportError:
    from config import ABILITY_NAMES, CATALOG


GRANTS = {"armor_training", "weapon_training", "languages", "expertise_skills",
          "skill_proficiencies", "resistances", "prepared_spells", "at_will_self",
          "tool_proficiencies"}
BONUSES = {"ac", "hp", "speed", "initiative", "extra_cantrips"} | {
    f"skill.{key}" for key in CATALOG["skills"]
}
SENSES = {"darkvision", "blindsight"}


class Effects:
    """A fresh accumulator per calculation. Only server catalog entries supply rules."""

    def __init__(self, level, modifiers, proficiency, armor, shield, shield_trained):
        self.level = level
        self.values = {**modifiers, "proficiency": proficiency}
        self.armor = armor
        self.conditions = {"armored": armor["category"] != "none", "shield": shield,
                           "shield_trained": shield_trained}
        self.grants = defaultdict(list)
        self.bonuses = defaultdict(int)
        self.senses = dict.fromkeys(SENSES, 0)
        self.records = []
        self._rules = []

    def collect(self, source: str, definition: dict, selection=None):
        for rule in definition.get("effects", []):
            label = source + " · " + rule["name"] if "name" in rule else source
            self._rules.append((label, rule, selection))

    def grant(self, source: str, target: str, values):
        if target not in GRANTS:
            raise ValueError(f"Unknown grant {target} in {source}")
        for value in values:
            if value not in self.grants[target]:
                self.grants[target].append(value)
                self.records.append(dict(source=source, op="grant", target=target, value=value))

    def _matches(self, rule):
        when = rule.get("when", {})
        if set(when) - self.conditions.keys():
            raise ValueError(f"Unsupported or circular condition: {when}")
        return self.level >= rule.get("min_level", 1) and all(
            self.conditions[key] == expected for key, expected in when.items()
        )

    def _formula(self, source, rule):
        base = rule["base"]
        terms = [f"{source} {base}"]
        for ability in rule["abilities"]:
            value = self.values[ability]
            if ability == "dex" and rule.get("dex_cap") is not None:
                value = min(value, rule["dex_cap"])
            base += value
            terms.append(f"{ABILITY_NAMES[ability]}调整值 {value}")
        return base, source, " + ".join(terms)

    def resolve(self):
        for source, rule, selection in self._rules:
            if rule["op"] != "grant" or not self._matches(rule):
                continue
            value = selection if rule.get("from_selection") else rule["value"]
            if value is not None:
                self.grant(source, rule["target"], value if isinstance(value, list) else [value])

        armor = self.armor
        self.conditions["trained"] = armor["category"] in self.grants["armor_training"]
        formulas = []
        for source, rule, _ in self._rules:
            op = rule["op"]
            if op == "grant" or not self._matches(rule):
                continue
            if op == "ac_formula":
                formulas.append(self._formula(source, rule))
                continue
            target = rule["target"]
            value = rule["value"]
            if isinstance(value, str):
                value = self.values[value]
            unit = max(value, rule.get("minimum", value))
            value = unit * self.level if rule.get("per_level") else unit
            if op == "add" and target in BONUSES:
                self.bonuses[target] += value
            elif op == "max" and target in SENSES:
                self.senses[target] = max(self.senses[target], value)
            else:
                raise ValueError(f"Unsupported effect {op}/{target} in {source}")
            record = dict(source=source, op=op, target=target, value=value)
            if rule.get("per_level"):
                record["per_level"] = unit
            self.records.append(record)

        # Normal unarmored AC is always an alternative to an optional feature.
        formulas.append(self._formula(armor["name"], {
            "base": armor["base_ac"], "dex_cap": armor["dex_cap"],
            "abilities": [] if armor["category"] == "heavy" else ["dex"],
        }))
        base, source, self.ac_trace = max(formulas, key=lambda entry: entry[0])
        self.records.append(dict(source=source, op="ac_formula", target="ac", value=base))
        self.ac = base + self.bonuses["ac"]

    def trace(self, target: str, base: str) -> str:
        terms = [base]
        for record in self.records:
            if record["op"] == "add" and record["target"] == target:
                name = record["source"].split(" · ")[-1]
                if target == "hp" and "per_level" in record:
                    if record["source"].startswith("族裔 · ") and self.level == 1:
                        terms.append(f"{name}（族裔每级生命值加值 {record['per_level']}）")
                    else:
                        terms.append(f"{name} {record['per_level']} × {self.level}")
                else:
                    terms.append(f"{name} {record['value']}")
        return " + ".join(terms)


def collect_effects(
    *, level: int, modifiers: dict, proficiency: int, class_data: dict, selections: dict,
    species_data: dict, species_stats: dict, class_skills: list, background_skills: list,
    languages: list, equipment: dict, background: dict, tool_id: str | None,
    active_spells: tuple[str, ...],
) -> Effects:
    armor = CATALOG["equipment"][equipment["armor_id"]]
    effects = Effects(level, modifiers, proficiency, armor, equipment["shield"],
                      class_data.get("shield_training", False))
    effects.grant("初始语言", "languages", languages)
    effects.grant("职业", "skill_proficiencies", class_skills)
    effects.grant("职业", "armor_training", class_data.get("armor_training", []))
    effects.grant("背景", "skill_proficiencies", background_skills)
    effects.grant("背景", "tool_proficiencies", background.get("tool_proficiencies", []) + ([tool_id] if tool_id else []))
    effects.collect("背景 · " + background.get("name", ""), background)
    effects.collect("职业 · " + class_data.get("name", ""), class_data)
    for feature in class_data.get("level_1_features", []):
        effects.collect("职业 · " + feature["name"], feature)
    for choice in class_data.get("level_1_choices", []):
        selected = selections.get(choice["id"])
        if selected is None:
            continue
        effects.collect("职业 · " + choice["name"], choice, selected)
        for option in choice.get("options", []):
            if option["id"] == selected:
                effects.collect(choice["name"] + " · " + option["name"], option)

    species_name = "族裔 · " + species_data.get("name", "")
    effects.collect(species_name, species_data)
    for lineage in species_data.get("lineages", []):
        if lineage["id"] == species_stats.get("lineage_id"):
            effects.collect("血系 · " + lineage["name"], lineage)
    if "skill_id" in species_stats:
        effects.grant(species_name, "skill_proficiencies", [species_stats["skill_id"]])
    effects.grant(species_name, "resistances", species_stats.get("resistances", []))
    if species_stats.get("darkvision"):
        effects.collect(species_name, {"effects": [
            {"op": "max", "target": "darkvision", "value": species_stats["darkvision"]}
        ]})

    for source, feat in (("背景", background.get("origin_feat_id")),
                         ("族裔", species_stats.get("origin_feat_id"))):
        if feat:
            effects.collect(source + "专长 · " + CATALOG["feats"][feat],
                            {"effects": CATALOG["feat_effects"].get(feat, [])})
    effects.collect("装备 · " + armor["name"], armor)
    if equipment["shield"]:
        effects.collect("装备 · 盾牌", CATALOG["shield"])
    # Casting permission and active spells are distinct. Repeated copies do not stack.
    for key in dict.fromkeys(active_spells):
        spell = CATALOG["spells"][key]
        effects.collect("法术 · " + spell["name"], spell)
    effects.resolve()
    return effects


def damage_after_resistance(derived: dict[str, Any], damage_type: str, amount: int) -> int:
    """Apply resistance once to a single damage type, rounded down."""
    if type(amount) is not int or amount < 0:
        raise ValueError("伤害必须是非负整数")
    resistances = derived.get("resistances", derived.get("species", {}).get("resistances", []))
    return amount // 2 if damage_type in resistances else amount
