"""Regression tests for catalog effects and recalculation without persistent state."""

from copy import deepcopy
import unittest

from backend.character_rules import calculate_derived, preview_character, recalculate_stats, validate_and_build
from backend.config import CATALOG
from backend.effects import damage_after_resistance
from backend.tests.test_character_creation import valid_payload


def monk_draft():
    payload = valid_payload()
    payload.update(class_id="monk", species_id="dwarf", background_id="farmer")
    payload["ability_generation"]["scores"] = dict(str=10, dex=15, con=13, int=12, wis=14, cha=8)
    payload["background_boosts"].update(str=0, wis=2)
    payload["choices"].update(class_skill_ids=["acrobatics", "insight"],
                              class_feature_selections={}, origin_feat_id="tough", species={})
    return payload


def build(payload):
    character, errors = validate_and_build(payload)
    if errors:
        raise AssertionError(errors)
    return character


class EffectsTest(unittest.TestCase):
    def test_dwarf_monk_farmer_combines_class_species_and_feat(self):
        character = build(monk_draft())
        stats = character["derived"]
        self.assertEqual(stats["armor_class"], 15)  # 10 + 2 Dex + 3 Wis
        self.assertEqual(stats["hit_points"]["maximum"], 13)  # 8 + 2 Con + 1 + 2
        trace = stats["calculation_trace"]
        self.assertIn("感知调整值 3", trace["armor_class"])
        self.assertIn("矮人刚毅", trace["hit_points"])
        self.assertIn("健壮", trace["hit_points"])
        self.assertEqual(stats["senses"]["darkvision"], 120)
        self.assertEqual(damage_after_resistance(stats, "毒素", 7), 3)
        self.assertEqual(damage_after_resistance(stats, "火焰", 7), 7)

    def test_human_extra_feat_and_background_feat_both_count(self):
        payload = monk_draft()
        payload["species_id"] = "human"
        payload["choices"]["species"] = dict(size="small", origin_feat_id="alert", skill_id="perception")
        stats = build(payload)["derived"]
        self.assertEqual(stats["initiative"], 4)
        self.assertEqual(stats["passive_perception"], 15)
        self.assertEqual(stats["hit_points"]["maximum"], 12)
        self.assertIn("警觉", stats["calculation_trace"]["initiative"])
        self.assertEqual(stats, preview_character(payload)[0])

    def test_shield_disables_monk_formula_but_not_barbarian_formula(self):
        shield = dict(armor_id="unarmored", shield=True)
        character = build(monk_draft())
        stats = recalculate_stats(character, equipment=shield)
        self.assertEqual(stats["armor_class"], 12)  # no shield training
        self.assertNotIn("无甲防御", stats["calculation_trace"]["armor_class"])
        payload = valid_payload()
        payload["class_id"] = "barbarian"
        payload["choices"].update(class_feature_selections={}, class_skill_ids=["survival", "nature"])
        stats = recalculate_stats(build(payload), equipment=shield)
        self.assertEqual(stats["armor_class"], 16)

    def test_armor_and_conditional_style(self):
        character = build(valid_payload())
        self.assertEqual(character["derived"]["armor_class"], 12)
        self.assertNotIn("防御", character["derived"]["calculation_trace"]["armor_class"])
        armored = recalculate_stats(character, equipment=dict(armor_id="scale_mail", shield=True),
                                    active_spells=["mage_armor"])
        self.assertEqual(armored["armor_class"], 19)  # 14 + 2 + shield + Defense
        self.assertIn("防御", armored["calculation_trace"]["armor_class"])
        heavy = recalculate_stats(character, equipment=dict(armor_id="chain_mail", shield=False))
        self.assertEqual(heavy["armor_class"], 17)
        self.assertNotIn("敏捷", heavy["calculation_trace"]["armor_class"])

    def test_ac_formulas_compete_and_identical_spells_do_not_stack(self):
        payload = monk_draft()
        payload["background_boosts"].update(str=2, wis=0)
        character = build(payload)
        character["derived"]["hit_points"].update(current=4, temporary=3)
        original = deepcopy(character)
        stats = recalculate_stats(character, active_spells=["mage_armor", "shield", "shield", "longstrider"])
        self.assertEqual(stats["armor_class"], 20)  # max(14, 15) + 5
        self.assertIn("法师护甲", stats["calculation_trace"]["armor_class"])
        self.assertEqual(stats["speed"], 40)
        self.assertEqual(stats["hit_points"]["current"], 4)
        self.assertEqual(stats["hit_points"]["temporary"], 3)
        self.assertEqual(character, original)
        self.assertEqual(recalculate_stats(character), original["derived"])

    def test_can_cast_is_distinct_from_active(self):
        payload = valid_payload()
        payload["class_id"] = "warlock"
        payload["choices"].update(class_skill_ids=["arcana", "deception"],
                                  class_feature_selections={"eldritch_invocation": "armor_of_shadows"})
        character = build(payload)
        self.assertEqual(character["derived"]["spellcasting"]["at_will_self"], ["mage_armor"])
        self.assertEqual(character["derived"]["armor_class"], 12)
        self.assertEqual(recalculate_stats(character, active_spells=["mage_armor"])["armor_class"], 15)

    def test_order_grants_and_minimum_skill_bonus(self):
        payload = valid_payload()
        payload["class_id"] = "cleric"
        payload["choices"].update(class_skill_ids=["insight", "religion"],
                                  class_feature_selections={"divine_order": "thaumaturge"})
        stats = build(payload)["derived"]
        self.assertEqual(stats["skills"]["religion"], 4)  # Int 1 + proficiency 2 + minimum 1
        self.assertEqual(stats["skills"]["arcana"], 2)
        self.assertEqual(stats["spellcasting"]["extra_cantrips"], 1)
        payload["choices"]["class_feature_selections"]["divine_order"] = "protector"
        stats = build(payload)["derived"]
        self.assertEqual(stats["skills"]["religion"], 3)
        self.assertIn("heavy", stats["armor_training"])
        self.assertIn("martial", stats["weapon_training"])

    def test_new_feature_needs_no_class_id_branch(self):
        cls = deepcopy(CATALOG["classes"]["fighter"])
        cls["level_1_features"].append({"name": "测试", "effects": [
            {"op": "add", "target": "speed", "value": 5},
            {"op": "add", "target": "speed", "value": 99, "min_level": 3},
            {"op": "grant", "target": "resistances", "value": "毒素"},
            {"op": "max", "target": "darkvision", "value": 60},
        ]})
        stats = calculate_derived(1, dict.fromkeys(("str", "dex", "con", "int", "wis", "cha"), 10),
                                  "test_class", cls, [], [], CATALOG["species"]["dwarf"], [],
                                  {"armor_id": "unarmored", "shield": False})
        self.assertEqual(stats["speed"], 35)
        self.assertEqual(stats["resistances"], ["毒素"])
        self.assertEqual(stats["senses"]["darkvision"], 120)
        self.assertEqual(damage_after_resistance(stats, "毒素", 11), 5)

    def test_every_species_and_class_can_preview_partial_choices(self):
        for species_id in CATALOG["species"]:
            for class_id in CATALOG["classes"]:
                with self.subTest(species=species_id, cls=class_id):
                    stats, errors = preview_character(dict(species_id=species_id, class_id=class_id))
                    self.assertFalse(errors)
                    self.assertIsNotNone(stats["hit_points"]["maximum"])
