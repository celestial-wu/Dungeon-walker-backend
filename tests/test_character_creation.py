"""Exercise API behavior against a temporary SQLite database."""

import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

IMPORT_DB = tempfile.TemporaryDirectory()
os.environ["DUNGEON_DB_PATH"] = str(Path(IMPORT_DB.name) / "import.sqlite3")
try:
    from backend import main
    from backend.progression import experience_cap_for_level, experience_progress, level_for_experience
    from backend.progression_service import award_experience
finally:
    os.environ.pop("DUNGEON_DB_PATH", None)


def valid_payload():
    return {
        "owner_id": "test-user",
        "name": "银叶·艾拉",
        "rule_set": "2024",
        "level": 1,
        "species_id": "human",
        "class_id": "fighter",
        "background_id": "soldier",
        "ability_generation": {
            "method": "standard_array",
            "scores": {"str": 15, "dex": 14, "con": 13, "int": 12, "wis": 10, "cha": 8},
        },
        "background_boosts": {"str": 2, "dex": 0, "con": 1, "int": 0, "wis": 0, "cha": 0},
        "choices": {
            "class_skill_ids": ["acrobatics", "perception"],
            "languages": ["common", "dwarvish", "elvish"],
            "origin_feat_id": "savage_attacker",
            "class_feature_selections": {"fighting_style": "defense"},
        },
    }


class CharacterCreationTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.old_database = main.app.config["DATABASE"]
        self.path = Path(self.directory.name) / "characters.sqlite3"
        main.app.config.update(TESTING=True, DATABASE=str(self.path))
        main.init_db()
        self.client = main.app.test_client()

    def tearDown(self):
        main.app.config["DATABASE"] = self.old_database
        self.directory.cleanup()

    def test_species_follow_2024_chapter_order(self):
        catalog = main.CATALOG
        names = [catalog["species"][key]["name"] for key in catalog["species_order"]]
        self.assertEqual(names, ["阿斯莫", "龙裔", "矮人", "精灵", "侏儒", "歌利亚", "半身人", "人类", "兽人", "提夫林"])
        for species in catalog["species"].values():
            self.assertEqual(species["traits"], list(species["trait_details"]))
        self.assertEqual(len(catalog["species"]["dragonborn"]["lineages"]), 10)
        self.assertEqual(len(catalog["species"]["goliath"]["lineages"]), 6)

    def test_aasimar_and_goliath_round_trip(self):
        for species, lineage, choices in [
            ("aasimar", None, {"size": "small"}), ("goliath", "stone", {}),
        ]:
            payload = valid_payload()
            payload.update(species_id=species, lineage_id=lineage)
            payload["choices"]["species"] = choices
            created = self.client.post("/api/v1/characters", json=payload)
            self.assertEqual(created.status_code, 201, created.json)
            saved = self.client.get("/api/v1/characters/" + created.json["character"]["id"]).json["character"]
            self.assertEqual(saved["lineage_id"], lineage)
            self.assertEqual(saved["choices"]["species"], choices)
            data = saved["derived"]["species"]
            if species == "aasimar":
                self.assertEqual((data["size"], data["speed"], data["darkvision"]), ("small", 30, 60))
                self.assertEqual(data["resistances"], ["光耀", "暗蚀"])
                self.assertEqual(data["cantrips"], ["光亮术"])
                self.assertEqual(data["spellcasting_ability"], "cha")
                self.assertNotIn("天启", data["traits"])
            else:
                self.assertEqual((data["size"], data["speed"]), ("medium", 35))
                self.assertEqual(data["lineage_name"], "石巨人 · 石之坚韧")
                self.assertNotIn("大型形态", data["traits"])

    def test_level_one_lineages_and_species_skills(self):
        cases = [
            ("dragonborn", "bronze", {}, {"resistances": ["闪电"], "breath_save_dc": 12}),
            ("elf", "wood_elf", {"skill_id": "insight", "spellcasting_ability": "wis"}, {"speed": 35, "cantrips": ["德鲁伊伎俩"]}),
            ("elf", "drow", {"skill_id": "survival", "spellcasting_ability": "int"}, {"darkvision": 120, "spell_save_dc": 11}),
            ("gnome", "forest_gnome", {"spellcasting_ability": "cha"}, {"prepared_spells": ["动物交谈"]}),
            ("tiefling", "infernal", {"size": "small", "spellcasting_ability": "int"}, {"cantrips": ["奇术", "火焰箭"], "resistances": ["火焰"]}),
            ("human", None, {"size": "medium", "skill_id": "nature", "origin_feat_id": "lucky"}, {"origin_feat_id": "lucky"}),
            ("orc", None, {}, {"darkvision": 120}),
            ("halfling", None, {}, {"size": "small"}),
        ]
        for species, lineage, choices, expected in cases:
            with self.subTest(species=species, lineage=lineage):
                payload = valid_payload()
                payload.update(species_id=species, lineage_id=lineage)
                payload["choices"]["species"] = choices
                character, errors = main.validate_and_build(payload)
                self.assertFalse(errors)
                for field, value in expected.items():
                    self.assertEqual(character["derived"]["species"][field], value)
                if "skill_id" in choices:
                    self.assertIn(choices["skill_id"], character["derived"]["skill_proficiencies"])
                self.assertEqual(character["choices"]["origin_feat_id"], "savage_attacker")

    def test_rejects_invalid_or_conflicting_species_choices(self):
        for species, lineage, choices in [
            ("aasimar", None, {"size": "large"}), ("aasimar", "cloud", {"size": "small"}),
            ("goliath", None, {}), ("goliath", "white", {}), ("goliath", "cloud", {"speed": 99}),
            ("dwarf", None, {"size": "small"}), ("dragonborn", [], {}), ("orc", None, []),
            ("elf", "drow", {"skill_id": "stealth", "spellcasting_ability": "wis"}),
            ("elf", "drow", {"skill_id": "perception", "spellcasting_ability": "wis"}),
            ("gnome", "rock_gnome", {"spellcasting_ability": "str"}),
            ("human", None, {"size": "small", "skill_id": "athletics", "origin_feat_id": "lucky"}),
            ("human", None, {"size": "medium", "skill_id": "nature", "origin_feat_id": "savage_attacker"}),
        ]:
            with self.subTest(species=species, lineage=lineage, choices=choices):
                payload = valid_payload()
                payload.update(species_id=species, lineage_id=lineage)
                payload["choices"]["species"] = choices
                self.assertEqual(self.client.post("/api/v1/characters", json=payload).status_code, 422)

    def test_catalog_contains_all_sixteen_2024_backgrounds(self):
        expected = {
            "acolyte", "artisan", "charlatan", "criminal", "entertainer", "farmer",
            "guard", "guide", "hermit", "merchant", "noble", "sage",
            "sailor", "scribe", "soldier", "wayfarer",
        }
        self.assertEqual(set(main.CATALOG["backgrounds"]), expected)
        for background in main.CATALOG["backgrounds"].values():
            self.assertEqual(len(background["skills"]), 2)
            self.assertEqual(len(background["ability_options"]), 3)
            self.assertIn(background["origin_feat_id"], main.CATALOG["feats"])

    def test_artisan_tool_choice_is_required_and_saved_as_proficiency(self):
        payload = valid_payload()
        payload["background_id"] = "artisan"
        payload["background_boosts"] = {"str": 2, "dex": 0, "con": 0, "int": 1, "wis": 0, "cha": 0}
        payload["choices"]["class_skill_ids"] = ["athletics", "perception"]
        payload["choices"]["origin_feat_id"] = "crafter"
        missing = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(missing.status_code, 422)
        self.assertTrue(any(error["field"] == "choices.background_tool_id" for error in missing.json["error"]["fields"]))
        payload["choices"]["background_tool_id"] = "carpenter_tools"
        response = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(response.status_code, 201)
        character = response.json["character"]
        self.assertEqual(character["choices"]["background_tool_id"], "carpenter_tools")
        self.assertIn("carpenter_tools", character["derived"]["tool_proficiencies"])

    def test_create_persists_unicode_and_server_stats(self):
        payload = valid_payload()
        payload["derived"] = {"armor_class": 999}
        response = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(response.status_code, 201)
        character = response.json["character"]
        self.assertEqual(character["derived"]["armor_class"], 12)
        self.assertEqual(character["derived"]["hit_points"]["maximum"], 12)
        self.assertEqual(character["name"], payload["name"])
        self.assertEqual(character["choices"]["details"], {})
        self.assertEqual(character["choices"]["equipment"], {"armor_id": "unarmored", "shield": False})
        with sqlite3.connect(self.path) as connection:
            row = connection.execute("SELECT name, derived_stats_json FROM characters").fetchone()
        self.assertEqual(row[0], payload["name"])
        self.assertEqual(json.loads(row[1])["armor_class"], 12)

    def test_preview_matches_saved_stats_and_does_not_create_characters(self):
        payload = valid_payload()
        payload["species_id"] = "dwarf"
        payload["background_id"] = "farmer"
        payload["choices"]["origin_feat_id"] = "tough"
        payload["choices"]["active_spells"] = ["shield"]
        payload["effects"] = [{"op": "add", "target": "hp", "value": 999}]
        payload["choices"]["effects"] = payload["effects"]
        preview = self.client.post("/api/v1/characters/preview", json=payload)
        self.assertEqual(preview.status_code, 200)
        with sqlite3.connect(self.path) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM characters").fetchone()[0], 0)
        created = self.client.post("/api/v1/characters", json=payload).json["character"]
        saved = self.client.get("/api/v1/characters/" + created["id"]).json["character"]
        self.assertEqual(preview.json["derived"], saved["derived"])
        self.assertEqual(saved["derived"]["armor_class"], 12)
        self.assertEqual(saved["derived"]["hit_points"]["maximum"], 15)
        self.assertNotIn("active_spells", saved["choices"])
        self.assertNotIn("effects", saved["choices"])

    def test_preview_handles_incomplete_and_invalid_inputs(self):
        path = "/api/v1/characters/preview"
        self.assertEqual(self.client.post(path, json={}).status_code, 200)
        for payload in ([], {"class_id": []}, {"choices": {"languages": [[]]}},
                        {"species_id": "human", "choices": {"species": {"skill_id": []}}},
                        {"ability_generation": {"scores": {"wis": True}}}):
            self.assertEqual(self.client.post(path, json=payload).status_code, 422)
        self.assertEqual(self.client.post("/api/v1/characters", json={"partial": True}).status_code, 422)

    def test_idempotent_replay_and_conflict(self):
        payload = valid_payload()
        headers = {"Idempotency-Key": "unique-create"}
        first = self.client.post("/api/v1/characters", json=payload, headers=headers)
        replay = self.client.post("/api/v1/characters", json=payload, headers=headers)
        self.assertEqual(first.status_code, 201)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(first.json["character"]["id"], replay.json["character"]["id"])
        payload["name"] = "另一个角色"
        conflict = self.client.post("/api/v1/characters", json=payload, headers=headers)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json["error"]["code"], "IDEMPOTENCY_KEY_REUSED")

    def test_three_character_limit(self):
        for index in range(3):
            payload = valid_payload()
            payload["name"] += str(index)
            self.assertEqual(self.client.post("/api/v1/characters", json=payload).status_code, 201)
        response = self.client.post("/api/v1/characters", json=valid_payload())
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json["error"]["code"], "CHARACTER_LIMIT_REACHED")

    def test_character_slot_shows_class_current_health_and_empty_region(self):
        self.client.post("/api/v1/auth/register", json={"username": "player1", "password": "test-pass"})
        character = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]
        stats = character["derived"]
        stats["hit_points"]["current"] = 0
        with sqlite3.connect(self.path) as connection:
            connection.execute("UPDATE characters SET derived_stats_json = ? WHERE id = ?",
                               (json.dumps(stats), character["id"]))
        page = self.client.get("/characters").get_data(as_text=True)
        self.assertIn('<p class="slot-class">战士</p>', page)
        self.assertIn('<strong>0 / 12</strong>', page)
        self.assertIn('class="slot-hp" value="0" max="12"', page)
        self.assertEqual(page.count('class="slot-stats"'), 1)
        self.assertIn("冒险地区 <strong></strong>", " ".join(page.split()))

    def test_adventure_page_uses_selected_character_and_saved_stats(self):
        self.client.post("/api/v1/auth/register", json={"username": "player1", "password": "test-pass"})
        self.client.post("/api/v1/characters", json={**valid_payload(), "name": "另一位冒险者"})
        character = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]
        path = "/game/" + character["id"]
        self.assertIn(f'href="{path}"', self.client.get("/characters").text)
        stats = character["derived"]
        stats["hit_points"]["current"] = 0
        with sqlite3.connect(self.path) as connection:
            connection.execute("UPDATE characters SET derived_stats_json = ? WHERE id = ?",
                               (json.dumps(stats), character["id"]))

        page = self.client.get(path)
        self.assertEqual(page.status_code, 200)
        self.assertIn(character["name"], page.text)
        self.assertNotIn("另一位冒险者", page.text)
        self.assertIn('value="0" max="12"', page.text)
        self.assertIn("察觉", page.text)
        self.assertIn("矮人语", page.text)
        self.assertIn('role="log"', page.text)
        self.assertIn('data-feature="explore"', page.text)

    def test_adventure_page_requires_logged_in_owner(self):
        self.client.post("/api/v1/auth/register", json={"username": "owner", "password": "test-pass"})
        character = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]
        path = "/game/" + character["id"]
        other = main.app.test_client()
        self.assertEqual(other.get(path).location, "/login?next=" + path)
        other.post("/api/v1/auth/register", json={"username": "other", "password": "test-pass"})
        self.assertEqual(other.get(path).location, "/characters")

    def test_experience_awards_persist_and_automatically_level_up_to_cap(self):
        self.client.post("/api/v1/auth/register", json={"username": "owner", "password": "test-pass"})
        character = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]
        self.assertEqual(character["experience_points"], 0)
        self.assertEqual(character["experience"]["remaining"], 300)

        def award(amount):
            with closing(main.connect_db()) as connection:
                return award_experience(connection, character["id"], amount)

        at_299 = award(299)
        self.assertEqual((at_299["experience_points"], at_299["level"]), (299, 1))
        self.assertEqual(at_299["experience"]["next_level_total"], 300)

        at_300 = award(1)
        self.assertEqual((at_300["experience_points"], at_300["level"]), (300, 2))
        self.assertEqual(at_300["derived"]["hit_points"]["maximum"], 20)
        self.assertEqual(at_300["derived"]["hit_points"]["current"], 20)

        at_900 = award(600)
        self.assertEqual((at_900["experience_points"], at_900["level"]), (900, 3))
        self.assertTrue(at_900["experience"]["at_level_cap"])
        self.assertEqual(at_900["derived"]["hit_points"]["maximum"], 28)
        self.assertEqual(self.client.get("/api/v1/characters/" + character["id"]).json["character"], at_900)

        below_experience_cap = award(1799)
        self.assertEqual((below_experience_cap["experience_points"], below_experience_cap["level"]), (2699, 3))
        self.assertEqual(below_experience_cap["experience"]["remaining_to_experience_cap"], 0)
        self.assertTrue(below_experience_cap["experience"]["at_experience_cap"])
        beyond_cap = award(250)
        self.assertEqual((beyond_cap["experience_points"], beyond_cap["level"]), (2699, 3))
        self.assertTrue(beyond_cap["experience"]["at_level_cap"])
        capped_page = self.client.get("/game/" + character["id"]).get_data(as_text=True)
        self.assertIn("2699 / 2699", capped_page)
        self.assertIn("等级和经验均已达到当前上限", capped_page)

    def test_experience_display_and_awards_stay_server_side(self):
        character = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]
        path = f"/api/v1/characters/{character['id']}/experience"
        self.assertEqual(self.client.post(path, json={"amount": 300}).status_code, 404)

        self.client.post("/api/v1/auth/register", json={"username": "owner", "password": "test-pass"})
        character = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]
        path = f"/api/v1/characters/{character['id']}/experience"
        for amount in (0, -1, True, 1.5, "300"):
            with self.subTest(amount=amount), closing(main.connect_db()) as connection:
                with self.assertRaises(ValueError):
                    award_experience(connection, character["id"], amount)

        with closing(main.connect_db()) as connection:
            award_experience(connection, character["id"], 300)
        page = self.client.get("/game/" + character["id"]).get_data(as_text=True)
        self.assertIn("300 / 900", page)
        self.assertIn('class="slot-xp" value="300" max="900"', page)

        other = main.app.test_client()
        other.post("/api/v1/auth/register", json={"username": "other", "password": "test-pass"})
        self.assertEqual(other.post(path, json={"amount": 300}).status_code, 404)

    def test_experience_thresholds_and_cap_extension_to_level_twelve(self):
        self.assertEqual(experience_cap_for_level(), 2699)
        self.assertEqual(level_for_experience(2699), 3)
        self.assertEqual(level_for_experience(2700, max_level=12), 4)
        self.assertEqual(experience_cap_for_level(12), None)
        capped = experience_progress(2699)
        self.assertEqual((capped["level"], capped["remaining_to_experience_cap"]), (3, 0))
        with self.assertRaises(ValueError):
            experience_cap_for_level(True)

    def test_experience_migration_backfills_existing_levels(self):
        self.client.post("/api/v1/auth/register", json={"username": "owner", "password": "test-pass"})
        character = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]
        with sqlite3.connect(self.path) as connection:
            connection.execute("UPDATE characters SET level = 2 WHERE id = ?", (character["id"],))
            connection.execute("ALTER TABLE characters DROP COLUMN experience_points")

        main.init_db()
        saved = self.client.get("/api/v1/characters/" + character["id"]).json["character"]
        self.assertEqual(saved["experience_points"], 300)
        with sqlite3.connect(self.path) as connection:
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_delete_character_releases_slot_and_updates_pages(self):
        self.client.post("/api/v1/auth/register", json={"username": "player1", "password": "test-pass"})
        ids = []
        for index in range(main.MAX_CHARACTERS_PER_USER):
            payload = {**valid_payload(), "name": f"角色{index}"}
            created = self.client.post("/api/v1/characters", json=payload)
            ids.append(created.json["character"]["id"])
        self.assertEqual(self.client.post("/api/v1/characters", json=valid_payload()).status_code, 409)
        path = "/api/v1/characters/" + ids[1]
        self.assertEqual(self.client.delete(path).status_code, 204)
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.delete(path).status_code, 404)
        remaining = self.client.get("/api/v1/me").json["characters"]
        self.assertCountEqual([character["id"] for character in remaining], [ids[0], ids[2]])
        slots = self.client.get("/characters").get_data(as_text=True)
        self.assertEqual(slots.count('class="slot-delete"'), 2)
        self.assertNotIn(ids[1], slots)
        wizard = self.client.get("/characters/new").get_data(as_text=True)
        self.assertIn(ids[0], wizard)
        self.assertNotIn(ids[1], wizard)
        self.assertEqual(self.client.post("/api/v1/characters", json=valid_payload()).status_code, 201)

    def test_only_logged_in_owner_can_delete_character(self):
        self.client.post("/api/v1/auth/register", json={"username": "owner", "password": "test-pass"})
        character = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]
        path = "/api/v1/characters/" + character["id"]
        other = main.app.test_client()
        self.assertEqual(other.delete(path).status_code, 401)
        other.post("/api/v1/auth/register", json={"username": "other", "password": "test-pass"})
        self.assertEqual(other.delete(path).status_code, 404)
        self.assertEqual(self.client.get(path).json["character"], character)
        self.assertEqual(self.client.delete(path).status_code, 204)

    def test_malformed_json_and_content_type(self):
        self.assertEqual(self.client.post("/api/v1/characters", data="{}").status_code, 415)
        for raw in ("{", "null", "[]", "42"):
            response = self.client.post("/api/v1/characters", data=raw, content_type="application/json")
            self.assertEqual(response.status_code, 422)

    def test_invalid_types_are_field_errors(self):
        cases = [
            ("level", True), ("level", 1.0),
            ("lineage_id", 12), ("subclass_id", 12), ("details", []),
            ("equipment", []),
        ]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                payload = valid_payload()
                payload[field] = value
                self.assertEqual(self.client.post("/api/v1/characters", json=payload).status_code, 422)

    def test_nested_collection_types_do_not_raise(self):
        for key, value in (("class_skill_ids", [{}]), ("languages", [{}]), ("languages", [1, 2, 3])):
            payload = valid_payload()
            payload["choices"][key] = value
            response = self.client.post("/api/v1/characters", json=payload)
            self.assertEqual(response.status_code, 422)
        payload = valid_payload()
        payload["ability_generation"]["method"] = []
        self.assertEqual(self.client.post("/api/v1/characters", json=payload).status_code, 422)

    def test_point_buy_requires_spending_all_27_points(self):
        payload = valid_payload()
        payload["ability_generation"] = {
            "method": "point_buy",
            "scores": {key: 8 for key in ("str", "dex", "con", "int", "wis", "cha")},
        }
        response = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(response.status_code, 422)

    def test_point_buy_rejects_spending_more_than_27_points(self):
        payload = valid_payload()
        payload["ability_generation"] = {
            "method": "point_buy",
            "scores": {"str": 15, "dex": 15, "con": 14, "int": 11, "wis": 8, "cha": 8},
        }
        response = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertTrue(any(error["field"] == "ability_generation.scores" for error in response.json["error"]["fields"]))

    def test_forged_equipment_stats_are_rejected(self):
        payload = valid_payload()
        payload["equipment"] = {"armor_class": 999, "shield_bonus": 999}
        response = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertTrue(any(error["field"] == "equipment" for error in response.json["error"]["fields"]))

    def test_background_skill_overlap_is_rejected(self):
        payload = valid_payload()
        payload["choices"]["class_skill_ids"] = ["athletics", "perception"]
        self.assertEqual(self.client.post("/api/v1/characters", json=payload).status_code, 422)

    def test_automatic_origin_feat(self):
        payload = valid_payload()
        del payload["choices"]["origin_feat_id"]
        response = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["character"]["choices"]["origin_feat_id"], "savage_attacker")

    def test_2024_language_choice_independent_of_species(self):
        payload = valid_payload()
        payload["species_id"] = "dwarf"
        payload["choices"]["languages"] = ["common", "goblin", "gnomish"]
        response = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(response.status_code, 201)
        payload["choices"]["languages"] = ["common", "goblin", "unknown-language"]
        self.assertEqual(self.client.post("/api/v1/characters", json=payload).status_code, 422)

    def test_general_language_choices_must_be_standard(self):
        for language in ("druidic", "thieves_cant", "undercommon"):
            with self.subTest(language=language):
                payload = valid_payload()
                payload["choices"]["languages"] = ["common", language, "elvish"]
                response = self.client.post("/api/v1/characters", json=payload)
                self.assertEqual(response.status_code, 422)
                self.assertTrue(any(error["field"] == "choices.languages" for error in response.json["error"]["fields"]))

    def test_rolled_scores_require_matching_dice(self):
        payload = valid_payload()
        payload["ability_generation"] = {
            "method": "rolled",
            "scores": {"str": 15, "dex": 14, "con": 13, "int": 12, "wis": 10, "cha": 8},
            "rolls": {
                "str": [6, 5, 4, 1], "dex": [6, 5, 3, 2], "con": [6, 4, 3, 2],
                "int": [6, 4, 2, 2], "wis": [4, 3, 3, 2], "cha": [4, 2, 2, 2],
            },
        }
        response = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(response.status_code, 201)
        payload["ability_generation"].pop("rolls")
        self.assertEqual(self.client.post("/api/v1/characters", json=payload).status_code, 422)
        payload["ability_generation"]["rolls"] = {
            "str": [6, 5, 3, 1], "dex": [6, 5, 3, 2], "con": [6, 4, 3, 2],
            "int": [6, 4, 2, 2], "wis": [4, 3, 3, 2], "cha": [4, 2, 2, 2],
        }
        self.assertEqual(self.client.post("/api/v1/characters", json=payload).status_code, 422)

    def test_dwarf_adds_one_hit_point_per_level(self):
        payload = valid_payload()
        payload["species_id"] = "dwarf"
        response = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(response.status_code, 201)
        character = response.json["character"]
        self.assertEqual(character["derived"]["hit_points"]["maximum"], 13)
        self.assertIn("族裔每级生命值加值 1", character["derived"]["calculation_trace"]["hit_points"])

    def test_starting_armor_is_not_granted(self):
        payload = valid_payload()
        payload["equipment"] = {"armor_id": "chain_mail", "shield": False}
        response = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertTrue(any(error["field"] == "equipment" for error in response.json["error"]["fields"]))

    def test_barbarian_starts_unarmored_without_shield(self):
        payload = valid_payload()
        payload["class_id"] = "barbarian"
        payload["choices"]["class_skill_ids"] = ["nature", "perception"]
        payload["choices"]["class_feature_selections"] = {}
        response = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["character"]["derived"]["armor_class"], 14)
        self.assertFalse(response.json["character"]["derived"]["equipment"]["shield"])

    def test_cleric_must_choose_level_one_divine_order(self):
        payload = valid_payload()
        payload["class_id"] = "cleric"
        payload["choices"]["class_skill_ids"] = ["insight", "medicine"]
        payload["choices"]["class_feature_selections"] = {"divine_order": "protector"}
        response = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["character"]["choices"]["class_feature_selections"]["divine_order"], "protector")
        del payload["choices"]["class_feature_selections"]["divine_order"]
        self.assertEqual(self.client.post("/api/v1/characters", json=payload).status_code, 422)

    def test_rogue_expertise_uses_double_proficiency(self):
        payload = valid_payload()
        payload["class_id"] = "rogue"
        payload["choices"]["class_skill_ids"] = ["acrobatics", "deception", "perception", "stealth"]
        payload["choices"]["class_feature_selections"] = {"expertise": ["perception", "stealth"], "rogue_language": "abyssal"}
        response = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(response.status_code, 201)
        character = response.json["character"]
        self.assertEqual(character["derived"]["skills"]["perception"], 4)
        self.assertEqual(character["derived"]["skills"]["stealth"], 6)
        self.assertIn("thieves_cant", character["derived"]["languages"])
        self.assertIn("abyssal", character["derived"]["languages"])
        payload["choices"]["class_feature_selections"]["rogue_language"] = "dwarvish"
        self.assertEqual(self.client.post("/api/v1/characters", json=payload).status_code, 422)

    def test_druidic_is_automatic_for_druids(self):
        payload = valid_payload()
        payload["class_id"] = "druid"
        payload["choices"]["class_skill_ids"] = ["nature", "perception"]
        payload["choices"]["class_feature_selections"] = {"primal_order": "magician"}
        response = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(response.status_code, 201)
        self.assertIn("druidic", response.json["character"]["derived"]["languages"])

    def test_warlock_must_choose_a_level_one_invocation(self):
        payload = valid_payload()
        payload["class_id"] = "warlock"
        payload["choices"]["class_skill_ids"] = ["arcana", "deception"]
        payload["choices"]["class_feature_selections"] = {}
        self.assertEqual(self.client.post("/api/v1/characters", json=payload).status_code, 422)
        payload["choices"]["class_feature_selections"] = {"eldritch_invocation": "pact_of_the_tome"}
        response = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(response.status_code, 201)
        payload["choices"]["class_feature_selections"]["eldritch_invocation"] = "fiendish_vigor"
        self.assertEqual(self.client.post("/api/v1/characters", json=payload).status_code, 422)

    def test_legacy_client_does_not_persist_retired_field(self):
        payload = valid_payload()
        payload["alignment"] = "neutral_good"
        response = self.client.post("/api/v1/characters", json=payload)
        self.assertEqual(response.status_code, 201)
        self.assertNotIn("alignment", response.json["character"])
        with sqlite3.connect(self.path) as connection:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(characters)")}
            stored = connection.execute("SELECT request_payload_json FROM characters").fetchone()[0]
        self.assertNotIn("alignment", columns)
        self.assertNotIn("alignment", json.loads(stored))

    def test_migrate_legacy_character_preserves_stats_and_retry_key(self):
        headers = {"Idempotency-Key": "before-migration"}
        payload = valid_payload()
        original = self.client.post("/api/v1/characters", json=payload, headers=headers).json["character"]
        old_request = json.dumps({**payload, "alignment": "lawful_good"}, ensure_ascii=False)
        with sqlite3.connect(self.path) as connection:
            connection.execute("ALTER TABLE characters ADD COLUMN alignment TEXT")
            connection.execute("UPDATE characters SET alignment='lawful_good', request_payload_json=?", (old_request,))
        main.init_db()
        main.init_db()
        with sqlite3.connect(self.path) as connection:
            self.assertNotIn("alignment", [row[1] for row in connection.execute("PRAGMA table_info(characters)")])
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        saved = self.client.get("/api/v1/characters/" + original["id"]).json["character"]
        self.assertEqual(original, saved)
        replay = self.client.post("/api/v1/characters", json=payload, headers=headers)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json["character"], original)
        payload["name"] = "另一个名字"
        self.assertEqual(self.client.post("/api/v1/characters", json=payload, headers=headers).status_code, 409)

    def test_existing_database_gets_migration(self):
        with sqlite3.connect(self.path) as connection:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(characters)")}
        self.assertIn("request_payload_json", columns)
        main.init_db()


if __name__ == "__main__":
    unittest.main()
