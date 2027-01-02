"""Exercise the stage 2 actions without binding a socket or using a live database."""

import json
import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

import game_catalog as catalog
import game_service
with tempfile.TemporaryDirectory() as import_dir, patch.dict(
    os.environ, DUNGEON_DB_PATH=str(Path(import_dir) / "import.sqlite3")
):
    import main
from database_audit import audit_database
from currency_service import apply_currency_delta
from inventory_service import grant_inventory_item
from tests import economy_fixture as fixture
from tests.test_game_actions import valid_payload


BUY = {"offer_id": "scrap", "quantity": 2}
CRAFT = {"recipe_id": "potion"}
EARN = {"activity_id": "watch"}
EXCHANGE = {"from_unit": "gold", "to_unit": "silver", "quantity": 1}


class EquipmentEconomyTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "economy.sqlite3"
        self.enter_patch(patch.dict(main.app.config, DATABASE=str(self.path), TESTING=True))
        for key in vars(fixture):
            if key.isupper():
                # Use only fixture offers, apart from the base item labels they reference.
                self.enter_patch(patch.dict(getattr(catalog, key), deepcopy(getattr(fixture, key)),
                                            clear=key != "ITEM_CATALOG"))
        main.init_db()
        self.client = main.app.test_client()
        self.client.post("/api/v1/auth/register", json={"username": "economy", "password": "test-pass"})
        self.character = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]
        self.cid = self.character["id"]
        self.url = "/api/v1/game/" + self.cid
        self.token = None

    def enter_patch(self, context):
        context.start()
        self.addCleanup(context.stop)

    def state(self):
        response = self.client.get(self.url + "/state")
        self.assertEqual(response.status_code, 200, response.json)
        self.token = response.json["csrf_token"]
        return response.json["state"]

    def rows(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as conn:
            return conn.execute(sql, args).fetchall()

    def seed(self, item_id, quantity=1, metadata=None):
        with closing(main.connect_db()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            return grant_inventory_item(connection, self.cid, item_id, quantity, "seed-" + str(metadata), metadata)

    def act(self, name, payload, version=1, key=None, *, error=None):
        if not self.token:
            self.state()
        response = self.client.post(
            self.url + "/actions",
            json={"action": name, "expected_state_version": version, "payload": payload},
            headers={"Idempotency-Key": key or f"{name}-{version}", "X-CSRF-Token": self.token},
        )
        if error:
            self.assertEqual(response.json["error"]["code"], error, response.json)
            self.assertGreaterEqual(response.status_code, 400)
        else:
            self.assertEqual(response.status_code, 200, response.json)
            self.assertEqual(response.json["state_version"], version + 1)
            self.assertEqual(response.json["logs"][0]["detail"], {"action": name, **response.json["result"]})
        return response.json

    def test_catalog_read_only_owner_and_csrf(self):
        path = self.url + "/economy"
        other = main.app.test_client()
        self.assertEqual(other.get(path).status_code, 401)
        other.post("/api/v1/auth/register", json={"username": "visitor", "password": "test-pass"})
        self.assertEqual(other.get(path).status_code, 404)
        self.assertEqual(self.client.get(path + "?location_id=camp").status_code, 422)
        info = self.client.get(path).json
        self.assertEqual(info["state_version"], 1)
        self.assertRegex(info["offers"][0].pop("offer_version"), r"^[0-9a-f]{64}$")
        self.assertEqual(info["offers"], [{"id": "scrap", "name": "银质碎片", "price_copper": 5, "remaining": 3}])
        self.assertEqual(info["activities"][0]["skill"], "察觉")
        self.assertNotIn("dc", info["activities"][0])
        self.assertEqual(info["recipes"][0]["ingredients"][0]["quantity"], 2)
        self.assertEqual(self.client.post(self.url + "/actions", json={}).status_code, 403)
        self.assertEqual(self.rows("SELECT * FROM game_states"), [])
        self.assertEqual(self.rows("SELECT * FROM character_wallets"), [])
        self.state()
        body = {"action": "shop.buy", "expected_state_version": 1, "payload": BUY}
        other_id = other.post("/api/v1/characters", json=valid_payload()).json["character"]["id"]
        token = other.get(f"/api/v1/game/{other_id}/state").json["csrf_token"]
        reply = other.post(self.url + "/actions", json=body, headers={"Idempotency-Key": "key", "X-CSRF-Token": token})
        self.assertEqual(reply.status_code, 404)
        self.assertFalse(self.rows("SELECT * FROM shop_purchases"))

    def test_initial_assets_once_and_no_retroactive_grants(self):
        first = self.state()
        self.assertEqual(first["currency"], {"gold": 1, "silver": 2, "copper": 5, "copper_total": 125})
        self.assertEqual([row["equip_slot"] for row in first["inventory"]], ["armor", "shield"])
        catalog.INITIAL_ASSETS.update(copper=500, items={"healing-potion": 5})
        self.assertEqual(self.state(), first)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM inventory_grant_events"), [(2,)])
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger"), [(125,)])

    def test_failed_initialization_rolls_back_state_wallet_and_grants(self):
        with patch.dict(catalog.INVENTORY_RULES, max_stacks=1):
            response = self.client.get(self.url + "/state")
            self.assertEqual(response.json["error"]["code"], "CAPACITY_EXCEEDED")
        for table in ("game_states", "character_wallets", "inventory_stacks", "inventory_grant_events", "currency_ledger"):
            self.assertEqual(self.rows(f"SELECT * FROM {table}"), [])
        self.assertNotIn("initial_assets", self.client.get(self.url + "/inventory").json)
        self.assertEqual(len(self.state()["inventory"]), 2)
        self.assertEqual(len(self.client.get(self.url + "/inventory").json["initial_assets"]["items"]), 2)

    def test_initial_assets_receipt_is_read_only_owner_only_and_first_page_only(self):
        path = self.url + "/inventory"
        self.assertNotIn("initial_assets", self.client.get(path).json)
        for table in ("game_states", "character_wallets", "inventory_grant_events", "currency_ledger"):
            self.assertFalse(self.rows(f"SELECT * FROM {table}"))
        self.state()
        other = main.app.test_client()
        self.assertEqual(other.get(path).status_code, 401)
        other.post("/api/v1/auth/register", json={"username": "visitor", "password": "test-pass"})
        self.assertEqual(other.get(path).status_code, 404)
        page = self.client.get(path + "?limit=1").json
        self.assertEqual(page["initial_assets"], {"copper": 125, "items": [
            {"item_id": "test-mail", "name": "测试链甲", "quantity": 1},
            {"item_id": "test-shield", "name": "测试盾牌", "quantity": 1},
        ]})
        self.assertTrue(page["has_more"])
        more = self.client.get(path, query_string={"after": page["next_cursor"]}).json
        self.assertNotIn("initial_assets", more)
        self.assertEqual(self.client.get(path + "?limit=1").json, page)
        self.assertEqual(self.state()["version"], 1)
        self.assertFalse(self.rows("SELECT * FROM game_logs"))

    def test_initial_assets_receipt_survives_merge_spending_removal_and_catalog_changes(self):
        catalog.INITIAL_ASSETS["items"] = {"silver-scrap": 2}
        self.seed("silver-scrap", 3)
        first = self.state()
        self.assertEqual(first["inventory"][0]["quantity"], 5)
        self.act("shop.buy", BUY)
        self.act("inventory.drop", {"stack_id": first["inventory"][0]["id"], "quantity": 7}, 2)
        catalog.INITIAL_ASSETS.clear()
        page = self.client.get(self.url + "/inventory").json
        self.assertEqual(page["inventory"], [])
        self.assertEqual(page["currency"]["copper_total"], 115)
        self.assertEqual(page["initial_assets"], {"copper": 125, "items": [
            {"item_id": "silver-scrap", "name": "银质碎片", "quantity": 2},
        ]})
        with patch.dict(catalog.ITEM_CATALOG, clear=True):
            item = self.client.get(self.url + "/inventory").json["initial_assets"]["items"][0]
            self.assertEqual(item, {"item_id": "silver-scrap", "name": "silver-scrap", "quantity": 2})

    def test_initial_assets_disabled_never_retroactive_or_confused_with_other_grants(self):
        with patch.dict(catalog.INITIAL_ASSETS, clear=True):
            self.state()
        with closing(main.connect_db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            apply_currency_delta(conn, self.cid, 42, "other", "seed")
            grant_inventory_item(conn, self.cid, "trail-ration", 1, f"initial:{self.cid}:1:other")
        self.assertEqual(self.state()["currency"]["copper_total"], 42)
        self.assertNotIn("initial_assets", self.client.get(self.url + "/inventory").json)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM inventory_grant_events"), [(1,)])

    def test_initial_assets_exact_copper_only_and_items_only_are_character_specific(self):
        amount = 2**63 - 1
        with patch.dict(catalog.INITIAL_ASSETS, copper=amount, clear=True):
            self.state()
        second = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]
        url = "/api/v1/game/" + second["id"]
        with patch.dict(catalog.INITIAL_ASSETS, items={"trail-ration": amount}, clear=True):
            self.assertEqual(self.client.get(url + "/state").status_code, 200)
        self.assertEqual(self.client.get(self.url + "/inventory").json["initial_assets"],
                         {"copper": amount, "copper_text": str(amount), "items": []})
        self.assertEqual(self.client.get(url + "/inventory").json["initial_assets"], {"copper": 0, "items": [
            {"item_id": "trail-ration", "name": "旅途口粮", "quantity": amount, "quantity_text": str(amount)},
        ]})

    def test_initial_assets_invalid_config_and_failed_first_action_allow_clean_retry(self):
        for value in ([], {"copper": True}, {"copper": -1}, {"copper": 2**63}, {"items": {"unknown": 1}},
                      {"items": {"trail-ration": 0}}, {"gold": 1}):
            with self.subTest(value=value), patch("economy_service.INITIAL_ASSETS", value):
                response = self.client.get(self.url + "/state")
                self.assertEqual(response.status_code, 500)
                self.assertEqual(response.json["error"]["code"], "INTERNAL_ERROR")
        body = {"action": "shop.buy", "expected_state_version": 1, "payload": {**BUY, "quantity": 99}}
        with closing(main.connect_db()) as conn, self.assertRaises(game_service.GameActionError):
            game_service.execute_action(conn, self.cid, self.character["owner_id"], body, "first")
        for table in ("game_states", "character_wallets", "inventory_stacks", "inventory_grant_events",
                      "currency_ledger", "game_logs", "game_action_requests"):
            self.assertFalse(self.rows(f"SELECT * FROM {table}"))
        self.assertEqual(self.state()["currency"]["copper_total"], 125)

    def test_initial_assets_concurrent_first_read_and_action_grant_once(self):
        gate = threading.Barrier(2)
        body = {"action": "shop.buy", "expected_state_version": 1, "payload": BUY}

        def purchase():
            with closing(main.connect_db()) as connection:
                gate.wait(timeout=5)
                return game_service.execute_action(connection, self.cid, self.character["owner_id"], body, "first")

        with ThreadPoolExecutor(1) as pool:
            action = pool.submit(purchase)
            gate.wait(timeout=5)
            self.assertIn(self.state()["currency"]["copper_total"], (125, 115))
            self.assertEqual(action.result(), self.act("shop.buy", BUY, key="first"))
        page = self.client.get(self.url + "/inventory").json
        self.assertEqual(page["state_version"], 2)
        self.assertEqual(page["currency"]["copper_total"], 115)
        self.assertEqual(page["initial_assets"]["copper"], 125)
        self.assertEqual(len(page["initial_assets"]["items"]), 2)
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger ORDER BY sequence"), [(125,), (-10,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM inventory_grant_events"), [(3,)])
        with closing(main.connect_db()) as connection:
            self.assertTrue(audit_database(connection)["ok"])

    def test_equipment_training_current_hp_level_up_and_removal(self):
        armor, shield = self.state()["inventory"]
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("UPDATE game_states SET hp_current=4, hp_temporary=2")
            connection.execute("UPDATE characters SET experience_points=290")
        equip = {"slot_id": "armor", "stack_id": armor["id"]}
        first = self.act("equipment.equip", equip)
        self.assertEqual(first["result"]["armor_class"], 17)
        self.assertEqual(self.act("equipment.equip", equip), first)
        self.act("equipment.equip", equip, 2, error="ACTION_NOT_ALLOWED")
        self.act("equipment.equip", {"slot_id": "shield", "stack_id": shield["id"]}, 2)
        state = self.state()
        self.assertEqual(state["armor_class"], 19)
        self.assertEqual(state["hp"], {"current": 4, "maximum": 12, "temporary": 2})
        self.assertEqual(state["inventory"][0]["equipped_slot"], "armor")
        self.assertEqual(state["equipment"]["shield"]["stack_id"], shield["id"])
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: 0
        main.app.config["GAME_CLOCK"] = lambda: 10
        run = self.act("exploration.start", {"location_id": "camp"}, 3)["result"]["run"]
        main.app.config["GAME_CLOCK"] = lambda: run["due_at"] / 1000
        self.act("adventure.resolve", {k: run[k] for k in ("run_id", "round_no", "run_version")}, 4)
        self.assertEqual(self.state()["armor_class"], 19)
        self.assertEqual(self.state()["hp"]["current"], 12)
        self.assertEqual(self.state()["character"]["level"], 2)
        self.act("equipment.unequip", {"slot_id": "armor"}, 5)
        self.act("equipment.unequip", {"slot_id": "shield"}, 6)
        self.assertEqual(self.state()["armor_class"], 12)
        self.assertEqual(self.state()["equipment"], {})
        self.assertEqual(self.state()["hp"], {"current": 12, "maximum": 20, "temporary": 2})
        self.act("equipment.unequip", {"slot_id": "shield"}, 7, error="ACTION_NOT_ALLOWED")

    def test_cannot_equip_foreign_bank_untrained_or_wrong_slot(self):
        armor, shield = self.state()["inventory"]
        self.act("equipment.equip", {"slot_id": "shield", "stack_id": armor["id"]}, error="ACTION_NOT_ALLOWED")
        self.act("equipment.equip", {"slot_id": "head", "stack_id": armor["id"]}, error="VALIDATION_FAILED")
        other_id = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]["id"]
        foreign = self.client.get(f"/api/v1/game/{other_id}/state").json["state"]["inventory"][0]
        self.act("equipment.equip", {"slot_id": "armor", "stack_id": foreign["id"]}, error="CONTENT_NOT_FOUND")
        derived = self.character["derived"]
        derived.update(armor_training=[], shield_training=False)
        with sqlite3.connect(self.path) as conn:
            conn.execute("UPDATE characters SET derived_stats_json=? WHERE id=?", (json.dumps(derived), self.cid))
        for stack in (armor, shield):
            self.act("equipment.equip", {"slot_id": stack["equip_slot"], "stack_id": stack["id"]},
                     error="ACTION_NOT_ALLOWED")
        self.act("bank.deposit", {"stack_id": armor["id"], "quantity": 1})
        self.act("equipment.equip", {"slot_id": "armor", "stack_id": armor["id"]}, 2, error="CONTENT_NOT_FOUND")

    def test_equipped_unit_is_reserved_for_all_inventory_paths(self):
        armor = self.state()["inventory"][0]
        self.seed("test-mail", 1)
        self.act("equipment.equip", {"slot_id": "armor", "stack_id": armor["id"]})
        selection = {"stack_id": armor["id"], "quantity": 1}
        self.act("inventory.move", {**selection, "container_id": "bank"}, 2)
        before = self.state()
        self.assertEqual(before["inventory"][0]["quantity"], 1)
        for action in ("bank.deposit", "inventory.drop"):
            self.act(action, selection, 3, error="ACTION_NOT_ALLOWED")
        with patch.dict(catalog.ITEM_USE_RULES, {"test-mail": {"heal_hp": 1}}):
            with sqlite3.connect(self.path) as conn:
                conn.execute("UPDATE game_states SET hp_current=1")
            self.act("inventory.use", selection, 3, error="ACTION_NOT_ALLOWED")
        catalog.CRAFT_RECIPES["potion"]["ingredients"] = {"test-mail": 1}
        self.act("craft.start", CRAFT, 3, error="INSUFFICIENT_ITEMS")
        self.assertEqual(self.state()["inventory"], before["inventory"])
        self.assertEqual(self.state()["version"], 3)
        self.assertEqual(self.client.delete("/api/v1/characters/" + self.cid).status_code, 204)
        self.assertFalse(self.rows("SELECT * FROM character_equipment"))

    def test_shop_confirmation_requires_reconfirmation_after_price_or_item_change(self):
        before = self.state()
        offer = self.client.get(self.url + "/economy").json["offers"][0]
        request = {**BUY, "offer_version": offer["offer_version"]}
        for change in ({"price_copper": 7}, {"discount_copper": 0}, {"item_id": "old-coin"}):
            with self.subTest(change=change), patch.dict(catalog.SHOP_OFFERS["scrap"], change):
                response = self.client.post(self.url + "/actions", json={
                    "action": "shop.buy", "expected_state_version": 1, "payload": request,
                }, headers={"Idempotency-Key": "checkout", "X-CSRF-Token": self.token})
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json["error"]["code"], "SHOP_OFFER_CHANGED")
        self.assertEqual(self.state(), before)
        for table in ("shop_purchases", "game_logs", "game_action_requests"):
            self.assertFalse(self.rows(f"SELECT * FROM {table}"))
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger"), [(125,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM inventory_grant_events"), [(2,)])

        with patch.dict(catalog.SHOP_OFFERS["scrap"], price_copper=7):
            updated = self.client.get(self.url + "/economy").json["offers"][0]
            self.assertEqual(updated["price_copper"], 6)
            confirmed = {**BUY, "offer_version": updated["offer_version"]}
            receipt = self.act("shop.buy", confirmed, key="checkout")
            self.assertEqual(receipt["result"]["cost_copper"], 12)
            self.assertEqual(receipt["result"]["balance_after"], 113)
        # After another price change, retry the exact purchase, not a new sale.
        self.assertEqual(self.act("shop.buy", confirmed, key="checkout"), receipt)
        self.assertEqual(self.rows("SELECT quantity FROM shop_purchases"), [(2,)])
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger ORDER BY sequence"), [(125,), (-12,)])

    def test_shop_confirmation_rechecks_stock_and_rejects_forged_amounts(self):
        before = self.state()
        offer = self.client.get(self.url + "/economy").json["offers"][0]
        request = {**BUY, "offer_version": offer["offer_version"]}
        for fields in ({"offer_version": None}, {"offer_version": ""}, {"price_copper": 1},
                       {"cost_copper": 0}, {"balance_after": 999}):
            self.act("shop.buy", {**request, **fields}, error="VALIDATION_FAILED")
        with patch.dict(catalog.SHOP_OFFERS["scrap"], stock=1):
            self.act("shop.buy", request, error="ACTION_NOT_ALLOWED")
        self.assertEqual(self.state(), before)
        with patch.dict(catalog.SHOP_OFFERS["scrap"], stock=2):
            receipt = self.act("shop.buy", request)
        self.assertEqual(receipt["result"]["balance_after"], 115)
        self.assertEqual(self.state()["inventory"][-1]["quantity"], 2)

    def test_shop_confirmation_large_total_is_exact(self):
        price = 2**53 + 1
        catalog.INITIAL_ASSETS["copper"] = 3 * price
        catalog.SHOP_OFFERS["scrap"].update(price_copper=price, discount_copper=0)
        self.state()
        offer = self.client.get(self.url + "/economy").json["offers"][0]
        self.assertEqual(offer["price_copper_text"], str(price))
        payload = {**BUY, "offer_version": offer["offer_version"]}
        result = self.act("shop.buy", payload)["result"]
        self.assertEqual(result["cost_copper_text"], str(2 * price))
        self.assertEqual(result["balance_after_text"], str(price))

    def test_purchase_crafting_replay_and_ledger_reconciliation(self):
        self.state()
        first = self.act("shop.buy", BUY)
        self.assertEqual(first["result"]["balance_after"], 115)
        self.assertEqual(self.act("shop.buy", BUY), first)
        self.act("shop.buy", {**BUY, "quantity": 1}, key="shop.buy-1", error="IDEMPOTENCY_KEY_REUSED")
        self.act("shop.buy", BUY, 2, error="ACTION_NOT_ALLOWED")
        self.assertEqual(self.client.get(self.url + "/economy").json["offers"][0]["remaining"], 1)
        crafted = self.act("craft.start", CRAFT, 2)
        self.assertEqual(self.act("craft.start", CRAFT, 2), crafted)
        self.assertEqual(self.state()["time_of_day"], "night")
        self.assertEqual(self.state()["currency"]["copper_total"], 112)
        self.assertEqual([s["item_id"] for s in self.state()["inventory"]], ["test-mail", "test-shield", "healing-potion"])
        self.act("craft.start", CRAFT, 3, error="INSUFFICIENT_ITEMS")
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger ORDER BY sequence"), [(125,), (-10,), (-3,)])
        self.assertEqual(self.rows("SELECT action_event_id FROM shop_purchases"), [(first["logs"][0]["event_id"],)])
        with closing(main.connect_db()) as conn:
            self.assertTrue(audit_database(conn)["ok"])

    def test_crafting_uses_multiple_stacks_and_frees_capacity_before_output(self):
        self.seed("silver-scrap", 1, {"grade": "A"})
        self.seed("silver-scrap", 1, {"grade": "B"})
        self.state()
        with patch.dict(catalog.INVENTORY_RULES, max_stacks=4):
            result = self.act("craft.start", CRAFT)["result"]
        self.assertEqual(len(result["consumed"]), 2)
        self.assertEqual(len(self.state()["inventory"]), 3)

    def test_craft_confirmation_rejects_changed_terms_and_can_reconfirm(self):
        self.seed("silver-scrap", 3)
        before = self.state()
        recipe = self.client.get(self.url + "/economy").json["recipes"][0]
        self.assertRegex(recipe["recipe_version"], r"^[0-9a-f]{64}$")
        payload = {**CRAFT, "recipe_version": recipe["recipe_version"]}
        for change in ({"ingredients": {"silver-scrap": 3}}, {"ingredients": {"old-coin": 2}},
                       {"output_id": "old-coin"}, {"output_quantity": 2},
                       {"cost_copper": 4}, {"advance_time": False}):
            with self.subTest(change=change), patch.dict(catalog.CRAFT_RECIPES["potion"], change):
                self.act("craft.start", payload, key="craft", error="CRAFT_RECIPE_CHANGED")
        for item in ("silver-scrap", "healing-potion"):
            with patch.dict(catalog.ITEM_CATALOG[item], name="改名后的物品"):
                self.act("craft.start", payload, key="craft", error="CRAFT_RECIPE_CHANGED")
        self.assertEqual(self.state(), before)
        for table in ("game_logs", "game_action_requests"):
            self.assertFalse(self.rows(f"SELECT * FROM {table}"))
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger"), [(125,)])

        with patch.dict(catalog.CRAFT_RECIPES["potion"], cost_copper=4):
            updated = self.client.get(self.url + "/economy").json["recipes"][0]
            self.assertEqual(updated["cost_copper"], 4)
            confirmed = {**CRAFT, "recipe_version": updated["recipe_version"]}
            receipt = self.act("craft.start", confirmed, key="craft")
        self.assertEqual(self.act("craft.start", confirmed, key="craft"), receipt)
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger ORDER BY sequence"), [(125,), (-4,)])
        state = self.state()
        self.assertEqual(state["currency"]["copper_total"], 121)
        self.assertEqual(state["time_of_day"], "night")
        self.assertEqual({s["item_id"]: s["quantity"] for s in state["inventory"]}, {
            "test-mail": 1, "test-shield": 1, "silver-scrap": 1, "healing-potion": 1,
        })

    def test_craft_confirmation_rechecks_materials_eligibility_and_capacity(self):
        before = self.state()
        recipe = self.client.get(self.url + "/economy").json["recipes"][0]
        payload = {**CRAFT, "recipe_version": recipe["recipe_version"]}
        for forged in ({"recipe_version": None}, {"recipe_version": ""}, {"cost_copper": 0},
                       {"ingredients": {}}, {"output_id": "old-coin"}, {"advance_time": False}):
            self.act("craft.start", {**payload, **forged}, error="VALIDATION_FAILED")
        with patch.dict(catalog.CRAFT_RECIPES["potion"], minimum_level=2):
            self.act("craft.start", payload, error="ACTION_NOT_ALLOWED")
        self.act("craft.start", payload, error="INSUFFICIENT_ITEMS")
        self.assertEqual(self.state(), before)

        self.seed("silver-scrap", 3)
        before = self.state()
        with patch.dict(catalog.INVENTORY_RULES, max_stacks=3):
            self.act("craft.start", payload, error="CAPACITY_EXCEEDED")
        self.assertEqual(self.state(), before)
        with closing(main.connect_db()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            apply_currency_delta(connection, self.cid, -123, "test.spend", "test-spend")
        low_balance = self.state()
        self.act("craft.start", payload, error="INSUFFICIENT_FUNDS")
        self.assertEqual(self.state(), low_balance)
        self.assertEqual(low_balance["inventory"], before["inventory"])
        self.assertEqual(low_balance["time_of_day"], before["time_of_day"])
        self.assertFalse(self.rows("SELECT * FROM game_logs"))
        self.assertFalse(self.rows("SELECT * FROM game_action_requests"))
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger ORDER BY sequence"), [(125,), (-123,)])

    def test_insufficient_funds_and_failure_after_debit_or_consumption(self):
        before = self.state()
        with patch.dict(catalog.SHOP_OFFERS["scrap"], price_copper=100):
            self.act("shop.buy", BUY, error="INSUFFICIENT_FUNDS")
        with patch.dict(catalog.INVENTORY_RULES, max_stacks=2):
            self.act("shop.buy", BUY, error="CAPACITY_EXCEEDED")
        self.assertEqual(self.state(), before)
        self.assertFalse(self.rows("SELECT * FROM shop_purchases"))
        self.seed("silver-scrap", 3)
        before = self.state()
        with patch.dict(catalog.INVENTORY_RULES, max_stacks=3):
            self.act("craft.start", CRAFT, error="CAPACITY_EXCEEDED")
        with patch.dict(catalog.CRAFT_RECIPES["potion"], cost_copper=126):
            self.act("craft.start", CRAFT, error="INSUFFICIENT_FUNDS")
        self.assertEqual(self.state(), before)
        self.assertFalse(self.rows("SELECT * FROM game_logs"))
        self.assertFalse(self.rows("SELECT * FROM game_action_requests"))
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger"), [(125,)])

    def income_activity(self):
        response = self.client.get(self.url + "/economy")
        self.assertEqual(response.status_code, 200, response.json)
        return response.json["activities"][0]

    def test_income_confirmation_preview_matches_all_rolls_and_extreme_difficulties(self):
        source = Mock(side_effect=[(i + 0.5) / 20 for i in range(20)])
        main.app.config["GAME_RANDOM_SOURCE"] = source
        rule = catalog.INCOME_ACTIVITIES["watch"]
        for dc, percent in ((1, 100), (3, 100), (4, 95), (22, 5), (23, 0), (2**63 - 1, 0)):
            with self.subTest(dc=dc), patch.dict(rule, dc=dc):
                activity = self.income_activity()
                self.assertEqual(activity["success_percent"], percent)
                self.assertNotIn("dc", activity)
        activity = self.income_activity()
        self.assertEqual(activity["success_percent"], 55)
        self.assertRegex(activity["activity_version"], r"^[0-9a-f]{64}$")
        source.assert_not_called()
        self.assertFalse(self.rows("SELECT * FROM game_states"))

        payload = {**EARN, "activity_version": activity["activity_version"]}
        successes = 0
        for die in range(1, 21):
            receipt = self.act("income.start", payload, die)
            result = receipt["result"]
            self.assertEqual(result["die"], die)
            self.assertEqual(result["success"], die >= 10)
            self.assertEqual(result["reward_copper"], 8 if die >= 10 else 0)
            self.assertEqual(result["time_of_day"], "night" if die % 2 else "day")
            self.assertEqual(self.act("income.start", payload, die), receipt)
            successes += result["success"]
        self.assertEqual(successes * 5, activity["success_percent"])
        self.assertEqual(source.call_count, 20)
        self.assertEqual(self.state()["currency"]["copper_total"], 125 + successes * 8)
        credits = self.rows("SELECT COUNT(*) FROM currency_ledger WHERE reason_code='income.start'")
        self.assertEqual(credits, [(successes,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM game_logs"), [(20,)])

    def test_income_confirmation_rejects_changed_terms_before_rolling_and_can_reconfirm(self):
        before = self.state()
        source = Mock(return_value=0.99)
        main.app.config["GAME_RANDOM_SOURCE"] = source
        activity = self.income_activity()
        payload = {**EARN, "activity_version": activity["activity_version"]}
        rule = catalog.INCOME_ACTIVITIES["watch"]
        for change in ({"name": "巡逻"}, {"skill_id": "stealth"}, {"dc": 13},
                       {"reward_copper": 9}, {"advance_time": False}):
            with self.subTest(change=change), patch.dict(rule, change):
                response = self.client.post(self.url + "/actions", json={
                    "action": "income.start", "expected_state_version": 1, "payload": payload,
                }, headers={"Idempotency-Key": "watch", "X-CSRF-Token": self.token})
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json["error"]["code"], "INCOME_ACTIVITY_CHANGED")
        self.assertEqual(self.state(), before)

        derived = self.character["derived"]
        derived["skills"]["perception"] = -1
        with closing(main.connect_db()) as connection, connection:
            connection.execute("UPDATE characters SET derived_stats_json=? WHERE id=?", (json.dumps(derived), self.cid))
        self.act("income.start", payload, key="watch", error="INCOME_ACTIVITY_CHANGED")
        source.assert_not_called()
        self.assertFalse(self.rows("SELECT * FROM game_logs"))
        self.assertFalse(self.rows("SELECT * FROM game_action_requests"))
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger"), [(125,)])

        with patch.dict(rule, reward_copper=9, advance_time=False):
            updated = self.income_activity()
            self.assertEqual(updated["success_percent"], 40)
            confirmed = {**EARN, "activity_version": updated["activity_version"]}
            receipt = self.act("income.start", confirmed, key="watch")
        self.assertEqual(receipt["result"]["bonus"], -1)
        self.assertEqual(receipt["result"]["balance_after"], 134)
        self.assertEqual(self.state()["time_of_day"], "day")
        self.assertEqual(self.act("income.start", confirmed, key="watch"), receipt)
        self.act("income.start", payload, key="watch", error="IDEMPOTENCY_KEY_REUSED")
        self.act("income.start", payload, key="other", error="STATE_VERSION_CONFLICT")
        source.assert_called_once_with()
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger ORDER BY sequence"), [(125,), (9,)])

    def test_income_confirmation_validates_intent_eligibility_and_rollback(self):
        before = self.state()
        source = Mock(return_value=0.45)
        main.app.config["GAME_RANDOM_SOURCE"] = source
        rule = catalog.INCOME_ACTIVITIES["watch"]
        activity = self.income_activity()
        payload = {**EARN, "activity_version": activity["activity_version"]}
        for fields in ({"activity_version": None}, {"activity_version": ""}, {"dc": 1}, {"bonus": 10},
                       {"success": True}, {"die": 20}, {"success_percent": 100}, {"reward_copper": 100},
                       {"skill_id": "stealth"}, {"advance_time": False}):
            with self.subTest(fields=fields):
                self.act("income.start", {**payload, **fields}, error="VALIDATION_FAILED")
        for change in ({"location_ids": {"river"}}, {"class_ids": {"wizard"}}, {"minimum_level": 2}):
            with self.subTest(change=change), patch.dict(rule, change):
                self.assertEqual(self.client.get(self.url + "/economy").json["activities"], [])
                self.act("income.start", payload, error="ACTION_NOT_ALLOWED")
        source.assert_not_called()
        with patch.object(game_service, "_write_action_log", side_effect=RuntimeError("test rollback")):
            with self.assertRaises(RuntimeError):
                self.act("income.start", payload)
        self.assertEqual(self.state(), before)
        self.assertFalse(self.rows("SELECT * FROM game_logs"))
        self.assertFalse(self.rows("SELECT * FROM game_action_requests"))
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger"), [(125,)])
        receipt = self.act("income.start", payload)
        self.assertEqual(receipt["result"]["balance_after"], 133)
        self.assertEqual(self.rows("SELECT action_event_id FROM currency_ledger WHERE reason_code='income.start'"),
                         [(receipt["logs"][0]["event_id"],)])
        with closing(main.connect_db()) as connection:
            self.assertTrue(audit_database(connection)["ok"])

    def test_income_confirmation_missing_or_invalid_skill_cannot_roll(self):
        before = self.state()
        source = Mock()
        main.app.config["GAME_RANDOM_SOURCE"] = source
        payload = {**EARN, "activity_version": self.income_activity()["activity_version"]}
        for skills in (None, {}, {"perception": True}, {"perception": "2"}):
            with self.subTest(skills=skills):
                derived = {**self.character["derived"], "skills": skills}
                with closing(main.connect_db()) as connection, connection:
                    connection.execute("UPDATE characters SET derived_stats_json=? WHERE id=?",
                                       (json.dumps(derived), self.cid))
                info = self.client.get(self.url + "/economy").json
                self.assertEqual(info["activities"], [])
                self.assertTrue(info["offers"])
                self.act("income.start", payload, error="INTERNAL_ERROR")
        source.assert_not_called()
        self.assertEqual(self.state(), before)

    def test_income_confirmation_concurrent_requests_credit_large_reward_once(self):
        reward = 2**53 + 1
        catalog.INCOME_ACTIVITIES["watch"]["reward_copper"] = reward
        activity = self.income_activity()
        self.assertEqual(activity["reward_copper_text"], str(reward))
        payload = {**EARN, "activity_version": activity["activity_version"]}
        body = {"action": "income.start", "payload": payload, "expected_state_version": 1}
        source = Mock(return_value=0.99)
        gate = threading.Barrier(2)

        def attempt(key):
            with closing(main.connect_db()) as connection:
                gate.wait(timeout=5)
                try:
                    receipt = game_service.execute_action(
                        connection, self.cid, self.character["owner_id"], body, key, random_source=source,
                    )
                    return receipt["result"]["balance_after_text"]
                except game_service.GameActionError as error:
                    return error.code

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(attempt, ("first", "second")))
        self.assertCountEqual(results, [str(125 + reward), "STATE_VERSION_CONFLICT"])
        source.assert_called_once_with()
        self.assertEqual(self.state()["time_of_day"], "night")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM game_logs"), [(1,)])
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger ORDER BY sequence"), [(125,), (reward,)])

    def test_roll_and_reward_are_server_owned_even_on_replay(self):
        source = Mock(side_effect=[0, 0.999999999, 0.45])
        main.app.config["GAME_RANDOM_SOURCE"] = source
        failed = self.act("income.start", EARN)
        self.assertEqual(failed["result"]["die"], 1)
        self.assertFalse(failed["result"]["success"])
        self.assertEqual(self.state()["time_of_day"], "night")
        self.assertEqual(self.act("income.start", EARN), failed)
        success = self.act("income.start", EARN, 2)
        self.assertEqual(success["result"]["die"], 20)
        self.assertEqual(success["result"]["reward_copper"], 8)
        self.assertEqual(self.act("income.start", EARN, 2), success)
        boundary = self.act("income.start", EARN, 3)["result"]
        self.assertEqual(boundary["die"] + boundary["bonus"], boundary["dc"])
        self.assertTrue(boundary["success"])
        self.assertEqual(source.call_count, 3)
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger ORDER BY sequence"), [(125,), (8,), (8,)])

    def exchange_catalog(self):
        response = self.client.get(self.url + "/economy")
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def test_exchange_confirmation_all_pairs_preserve_total_and_time(self):
        catalog_view = self.exchange_catalog()
        self.assertEqual(catalog_view["rates"], {"gold": 100, "silver": 10, "copper": 1})
        self.assertFalse(self.rows("SELECT * FROM character_wallets"))
        self.assertFalse(self.rows("SELECT * FROM game_states"))
        before = self.state()
        cases = [
            ("gold", "silver", 1, 10, (0, 12, 5)),
            ("silver", "copper", 12, 120, (0, 0, 125)),
            ("copper", "gold", 100, 1, (1, 0, 25)),
            ("gold", "copper", 1, 100, (0, 0, 125)),
            ("copper", "silver", 120, 12, (0, 12, 5)),
            ("silver", "gold", 10, 1, (1, 2, 5)),
        ]
        for version, (source, target, count, received, split) in enumerate(cases, 1):
            with self.subTest(source=source, target=target):
                view = self.exchange_catalog()
                self.assertEqual(view["exchange_wallet"], self.state()["currency"])
                self.assertEqual(view["state_version"], version)
                payload = {"from_unit": source, "to_unit": target, "quantity": count,
                           "exchange_version": view["exchange_version"]}
                receipt = self.act("currency.exchange", payload, version)
                self.assertEqual(receipt["result"]["received"], received)
                self.assertEqual(receipt["result"]["balance_after"], 125)
                self.assertEqual(self.act("currency.exchange", payload, version), receipt)
                state = self.state()
                self.assertEqual(state["time_of_day"], before["time_of_day"])
                self.assertEqual(state["currency"], dict(gold=split[0], silver=split[1], copper=split[2], copper_total=125))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM game_logs"), [(len(cases),)])
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger"), [(125,)])
        with closing(main.connect_db()) as connection:
            self.assertTrue(audit_database(connection)["ok"])

    def test_exchange_confirmation_changed_rates_require_new_confirmation(self):
        before = self.state()
        payload = {**EXCHANGE, "exchange_version": self.exchange_catalog()["exchange_version"]}
        for change in ({"gold": 120}, {"silver": 5}):
            with self.subTest(change=change), patch.dict(catalog.EXCHANGE_RATES, change):
                response = self.client.post(self.url + "/actions", json={
                    "action": "currency.exchange", "expected_state_version": 1, "payload": payload,
                }, headers={"Idempotency-Key": "swap", "X-CSRF-Token": self.token})
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json["error"]["code"], "EXCHANGE_RATES_CHANGED")
        self.assertEqual(self.state(), before)
        self.assertFalse(self.rows("SELECT * FROM wallet_denominations"))
        self.assertFalse(self.rows("SELECT * FROM game_action_requests"))
        self.assertFalse(self.rows("SELECT * FROM game_logs"))
        with patch.dict(catalog.EXCHANGE_RATES, silver=5):
            updated = self.exchange_catalog()
            self.assertEqual(updated["state_version"], 1)
            self.assertEqual(updated["exchange_wallet"], dict(gold=1, silver=5, copper=0, copper_total=125))
            confirmed = {**EXCHANGE, "exchange_version": updated["exchange_version"]}
            receipt = self.act("currency.exchange", confirmed, key="swap")
            self.assertEqual(receipt["result"]["received"], 20)
            self.assertEqual(self.exchange_catalog()["exchange_wallet"], dict(gold=0, silver=25, copper=0, copper_total=125))
        # A lost response must still replay the original settlement after a rate change.
        self.assertEqual(self.act("currency.exchange", confirmed, key="swap"), receipt)
        self.act("currency.exchange", payload, key="swap", error="IDEMPOTENCY_KEY_REUSED")
        self.assertEqual(self.rows("SELECT gold, silver, silver_copper FROM wallet_denominations"), [(0, 25, 5)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM game_logs"), [(1,)])
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger"), [(125,)])

    def test_exchange_confirmation_invalid_intent_disabled_rules_and_rollback(self):
        before = self.state()
        payload = {**EXCHANGE, "exchange_version": self.exchange_catalog()["exchange_version"]}
        for fields in ({"exchange_version": None}, {"exchange_version": ""}, {"exchange_version": 1},
                       {"received": 99}, {"rates": {}}, {"balance_after": 1}, {"from_unit": "platinum"},
                       {"quantity": True}, {"quantity": 0}, {"quantity": 1.5}, {"quantity": 2**63},
                       {"from_unit": "silver"}, {"from_unit": "copper", "quantity": 5}):
            with self.subTest(fields=fields):
                self.act("currency.exchange", {**payload, **fields}, error="VALIDATION_FAILED")
        self.act("currency.exchange", {**payload, "quantity": 2}, error="INSUFFICIENT_FUNDS")
        for rates in ({}, {"gold": 100, "silver": 3}, {"gold": 100, "silver": True}):
            with self.subTest(rates=rates), patch.dict(catalog.EXCHANGE_RATES, rates, clear=True):
                view = self.exchange_catalog()
                self.assertEqual(view["rates"], {})
                self.assertNotIn("exchange_version", view)
                self.assertNotIn("exchange_wallet", view)
                self.assertTrue(view["offers"])
                self.act("currency.exchange", payload, error="ACTION_NOT_ALLOWED")
        with patch.object(game_service, "_write_action_log", side_effect=RuntimeError("test rollback")):
            with self.assertRaises(RuntimeError):
                self.act("currency.exchange", payload)
        self.assertEqual(self.state(), before)
        self.assertFalse(self.rows("SELECT * FROM wallet_denominations"))
        self.assertFalse(self.rows("SELECT * FROM game_action_requests"))
        self.assertFalse(self.rows("SELECT * FROM game_logs"))
        self.assertEqual(self.act("currency.exchange", payload)["result"]["received"], 10)

    def test_exchange_confirmation_concurrent_submissions_settle_once(self):
        self.state()
        payload = {**EXCHANGE, "exchange_version": self.exchange_catalog()["exchange_version"]}
        body = {"action": "currency.exchange", "payload": payload, "expected_state_version": 1}
        gate = threading.Barrier(2)

        def attempt(key):
            with closing(main.connect_db()) as connection:
                gate.wait(timeout=5)
                try:
                    receipt = game_service.execute_action(connection, self.cid, self.character["owner_id"], body, key)
                    return receipt["result"]["received"]
                except game_service.GameActionError as error:
                    return error.code

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(attempt, ("first", "second")))
        self.assertCountEqual(results, [10, "STATE_VERSION_CONFLICT"])
        self.assertEqual(self.state()["currency"], dict(gold=0, silver=12, copper=5, copper_total=125))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM game_logs"), [(1,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM game_action_requests"), [(1,)])
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger"), [(125,)])

    def test_exchange_confirmation_large_amount_round_trip(self):
        total = 2**63 - 1
        catalog.INITIAL_ASSETS["copper"] = total
        before = self.state()["currency"]
        view = self.exchange_catalog()
        self.assertEqual(view["exchange_wallet"], before)
        self.assertEqual(before["gold_text"], str(total // 100))
        payload = {**EXCHANGE, "to_unit": "copper", "quantity": total // 100, "exchange_version": view["exchange_version"]}
        result = self.act("currency.exchange", payload)["result"]
        self.assertEqual(result["quantity_text"], str(total // 100))
        self.assertEqual(result["received_text"], str(total - 7))
        self.assertEqual(result["balance_after_text"], str(total))
        self.assertEqual(self.exchange_catalog()["exchange_wallet"]["copper_text"], str(total))
        reverse = {**payload, "from_unit": "copper", "to_unit": "gold", "quantity": total - 7}
        self.act("currency.exchange", reverse, 2)
        self.assertEqual(self.state()["currency"], before)
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger"), [(total,)])

    def test_exact_exchange_preserves_total_and_can_make_change(self):
        self.state()
        first = self.act("currency.exchange", EXCHANGE)
        self.assertEqual(self.act("currency.exchange", EXCHANGE), first)
        expected = {"gold": 0, "silver": 12, "copper": 5, "copper_total": 125}
        self.assertEqual(self.state()["currency"], expected)
        self.assertEqual(self.client.get(self.url + "/inventory").json["currency"], expected)
        self.act("currency.exchange", EXCHANGE, 2, error="INSUFFICIENT_FUNDS")
        self.act("currency.exchange", {**EXCHANGE, "from_unit": "copper"}, 2, error="VALIDATION_FAILED")
        self.act("currency.exchange", {**EXCHANGE, "to_unit": "gold"}, 2, error="VALIDATION_FAILED")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM currency_ledger"), [(1,)])
        self.act("shop.buy", BUY, 2)
        self.assertEqual(self.state()["currency"], {"gold": 1, "silver": 1, "copper": 5, "copper_total": 115})

    def test_invalid_rules_and_disabled_catalog_do_not_grant_assets(self):
        before = self.state()
        for rules, action, payload in (
            (catalog.SHOP_OFFERS, "shop.buy", BUY),
            (catalog.CRAFT_RECIPES, "craft.start", CRAFT),
            (catalog.INCOME_ACTIVITIES, "income.start", EARN),
            (catalog.EXCHANGE_RATES, "currency.exchange", EXCHANGE),
        ):
            with patch.dict(rules, clear=True):
                self.act(action, payload, error="ACTION_NOT_ALLOWED")
        with patch.dict(catalog.SHOP_OFFERS["scrap"], price_copper=True):
            with self.assertLogs("economy_service", level="ERROR"):
                self.act("shop.buy", BUY, error="INTERNAL_ERROR")
        self.assertEqual(self.state(), before)

    def test_unknown_ids_forged_fields_and_invalid_quantities(self):
        before = self.state()
        for name, payload in (
            ("shop.buy", {**BUY, "price_copper": 0}), ("income.start", {**EARN, "die": 20}),
            ("craft.start", {**CRAFT, "output_quantity": 9}), ("currency.exchange", {**EXCHANGE, "rate": 2}),
            ("equipment.equip", {"slot_id": "armor", "stack_id": "test", "armor_class": 50}),
            ("inventory.move", {"stack_id": "test", "quantity": 1, "container_id": "other"}),
            ("income.start", {"activity_id": []}),
        ):
            self.act(name, payload, error="VALIDATION_FAILED")
        for quantity in (0, -1, True, 1.5, "3", 2**63):
            self.act("shop.buy", {**BUY, "quantity": quantity}, error="VALIDATION_FAILED")
        self.act("shop.buy", {**BUY, "offer_id": "missing"}, error="CONTENT_NOT_FOUND")
        self.assertEqual(self.state(), before)

    def test_location_class_level_and_travel_fee(self):
        with patch.dict(catalog.CRAFT_RECIPES["potion"], class_ids={"wizard"}):
            self.act("craft.start", CRAFT, error="ACTION_NOT_ALLOWED")
        with patch.dict(catalog.INCOME_ACTIVITIES["watch"], minimum_level=2):
            self.act("income.start", EARN, error="ACTION_NOT_ALLOWED")
        with patch.dict(catalog.TRAVEL_RULES, cost_copper=126):
            self.act("travel.move", {"destination_id": "river"}, error="INSUFFICIENT_FUNDS")
        with patch.dict(catalog.TRAVEL_RULES, cost_copper=5):
            self.act("travel.move", {"destination_id": "river"})
        self.assertEqual(self.state()["currency"]["copper_total"], 120)
        self.assertEqual(self.client.get(self.url + "/economy").json["offers"], [])
        for name, payload in (("shop.buy", BUY), ("income.start", EARN), ("craft.start", CRAFT)):
            self.act(name, payload, 2, error="ACTION_NOT_ALLOWED")

    def travel_intent(self, destination="river"):
        response = self.client.get(self.url + "/travel")
        self.assertEqual(response.status_code, 200, response.json)
        route = next(r for r in response.json["routes"] if r["destination_id"] == destination)
        return {"destination_id": destination, "travel_version": route["travel_version"]}

    @patch.dict(catalog.TRAVEL_ROUTES, camp={"camp", "river", "tower"})
    def test_travel_confirmation_read_only_owner_and_routes(self):
        path = self.url + "/travel"
        other = main.app.test_client()
        self.assertEqual(other.get(path).status_code, 401)
        other.post("/api/v1/auth/register", json={"username": "visitor", "password": "test-pass"})
        self.assertEqual(other.get(path).status_code, 404)
        self.assertEqual(self.client.get(path + "?from_location_id=river").status_code, 422)
        info = self.client.get(path).json
        self.assertEqual(info["state_version"], 1)
        river, tower = info["routes"]
        self.assertRegex(river.pop("travel_version"), r"^[0-9a-f]{64}$")
        self.assertEqual(river, {
            "from_location_id": "camp", "destination_id": "river", "destination_name": "寇托斯河谷",
            "minimum_level": 1, "region": "寇托斯山脉", "travel_minutes": 30,
            "via": [], "free_return": True,
            "arrival_time_of_day": "night", "cost_copper": 0,
        })
        self.assertEqual((tower["destination_id"], tower["minimum_level"]), ("tower", 2))
        with patch.dict(catalog.TRAVEL_ROUTES, camp=set()):
            self.assertEqual(self.client.get(path).json["routes"], [])
        for table in ("game_states", "character_wallets", "currency_ledger", "game_logs"):
            self.assertFalse(self.rows(f"SELECT * FROM {table}"))

    @patch.dict(catalog.TRAVEL_RULES, cost_copper=5)
    @patch.dict(catalog.TRAVEL_LOCATIONS["river"], name="河谷渡口", travel_minutes=17)
    def test_travel_confirmation_charge_replay_and_return_route(self):
        payload = self.travel_intent()
        first = self.act("travel.move", payload)
        self.assertEqual(first["result"], {
            "from_location_id": "camp", "destination_id": "river", "destination_name": "河谷渡口",
            "cost_copper": 5, "travel_minutes": 17, "time_of_day": "night",
        })
        with patch.dict(catalog.TRAVEL_RULES, cost_copper=10):
            self.assertEqual(self.act("travel.move", payload), first)
        current = self.state()
        self.assertEqual(current["location"], {"id": "river", "name": "河谷渡口"})
        self.assertEqual(current["currency"]["copper_total"], 120)
        self.assertEqual(self.rows("SELECT action_event_id, delta_copper, balance_after FROM currency_ledger "
                                   "WHERE reason_code='travel.move'"), [(first["logs"][0]["event_id"], -5, 120)])
        info = self.client.get(self.url + "/travel").json
        self.assertEqual(info["state_version"], 2)
        self.assertEqual({r["destination_id"] for r in info["routes"]}, {"camp", "tower", "harbor"})
        self.assertTrue(all(r["from_location_id"] == "river" and r["arrival_time_of_day"] == "day"
                            for r in info["routes"]))
        with patch.dict(catalog.TRAVEL_RULES, cost_copper=0, advance_time=False):
            back = self.act("travel.move", self.travel_intent("camp"), 2)
            self.assertEqual(back["result"]["time_of_day"], "night")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM game_logs"), [(2,)])
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger ORDER BY sequence"), [(125,), (-5,)])

    def test_travel_confirmation_changed_terms_require_new_confirmation(self):
        before = self.state()
        payload = self.travel_intent()
        river = catalog.TRAVEL_LOCATIONS["river"]
        for rules, change in (
            (catalog.TRAVEL_RULES, {"cost_copper": 5}), (catalog.TRAVEL_RULES, {"advance_time": False}),
            (river, {"name": "新渡口"}), (river, {"travel_minutes": 31}), (river, {"minimum_level": 2}),
        ):
            with self.subTest(change=change), patch.dict(rules, change):
                self.assertNotEqual(payload, self.travel_intent())
                self.act("travel.move", payload, error="TRAVEL_ROUTE_CHANGED")
        with patch.dict(catalog.TRAVEL_ROUTES, camp={"tower"}):
            self.act("travel.move", payload, error="ACTION_NOT_ALLOWED")
        self.act("travel.move", {**payload, "destination_id": "harbor"}, error="TRAVEL_ROUTE_CHANGED")
        self.act("travel.move", self.travel_intent("tower"), error="ACTION_NOT_ALLOWED")
        self.assertEqual(self.state(), before)
        self.assertFalse(self.rows("SELECT * FROM game_logs"))
        self.assertFalse(self.rows("SELECT * FROM game_action_requests"))
        with patch.dict(catalog.TRAVEL_RULES, cost_copper=5):
            self.act("travel.move", self.travel_intent())
        self.assertEqual(self.state()["currency"]["copper_total"], 120)

    @patch.dict(catalog.TRAVEL_RULES, cost_copper=126)
    def test_travel_confirmation_rejects_bad_inputs_and_unaffordable_fares(self):
        before = self.state()
        payload = self.travel_intent()
        for change in ({"cost_copper": 0}, {"travel_minutes": 0}, {"time_of_day": "day"},
                       {"destination_id": []}, {"travel_version": None}, {"travel_version": ""}):
            self.act("travel.move", {**payload, **change}, error="VALIDATION_FAILED")
        self.act("travel.move", payload, error="INSUFFICIENT_FUNDS")
        for rules, change in (
            (catalog.TRAVEL_RULES, {"cost_copper": True}), (catalog.TRAVEL_RULES, {"cost_copper": -1}),
            (catalog.TRAVEL_RULES, {"cost_copper": 2**63}), (catalog.TRAVEL_RULES, {"advance_time": 1}),
            (catalog.TRAVEL_LOCATIONS["river"], {"travel_minutes": -1}),
            (catalog.TRAVEL_LOCATIONS["river"], {"minimum_level": 0}),
        ):
            with self.subTest(change=change), patch.dict(rules, change):
                self.assertEqual(self.client.get(self.url + "/travel").json["error"]["code"], "INTERNAL_ERROR")
                self.act("travel.move", payload, error="INTERNAL_ERROR")
        self.assertEqual(self.state(), before)
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger"), [(125,)])
        self.assertFalse(self.rows("SELECT * FROM game_logs"))

    @patch.dict(catalog.TRAVEL_RULES, cost_copper=125)
    def test_travel_confirmation_late_error_rolls_back_and_allows_retry(self):
        before = self.state()
        payload = self.travel_intent()
        with patch.object(game_service, "_write_action_log", side_effect=RuntimeError("test rollback")):
            with self.assertRaisesRegex(RuntimeError, "test rollback"):
                self.act("travel.move", payload)
        self.assertEqual(self.state(), before)
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger"), [(125,)])
        self.assertFalse(self.rows("SELECT * FROM game_logs"))
        self.assertFalse(self.rows("SELECT * FROM game_action_requests"))
        self.act("travel.move", payload)
        self.assertEqual(self.state()["currency"]["copper_total"], 0)
        with closing(main.connect_db()) as connection:
            self.assertTrue(audit_database(connection)["ok"])

    @patch.dict(catalog.TRAVEL_RULES, cost_copper=2**53 + 1)
    def test_travel_confirmation_concurrent_large_fare_deducted_once(self):
        fare = 2**53 + 1
        catalog.INITIAL_ASSETS["copper"] = fare * 2
        self.state()
        self.assertEqual(self.client.get(self.url + "/travel").json["routes"][0]["cost_copper_text"], str(fare))
        body = {"action": "travel.move", "payload": self.travel_intent(), "expected_state_version": 1}
        gate = threading.Barrier(2)

        def attempt(key):
            with closing(main.connect_db()) as connection:
                gate.wait(timeout=5)
                try:
                    receipt = game_service.execute_action(connection, self.cid, self.character["owner_id"], body, key)
                    return receipt["result"]["cost_copper_text"]
                except game_service.GameActionError as error:
                    return error.code

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(attempt, ("first", "second")))
        self.assertCountEqual(results, [str(fare), "STATE_VERSION_CONFLICT"])
        self.assertEqual(self.state()["currency"]["copper_total_text"], str(fare))
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger ORDER BY sequence"), [(2 * fare,), (-fare,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM game_action_requests"), [(1,)])
        logs = self.client.get(self.url + "/state").json["logs"]
        self.assertEqual([log["detail"]["cost_copper_text"] for log in logs], [str(fare)])

    def test_capacity_summary_read_only_optional_limits_and_ownership(self):
        path = self.url + "/inventory"
        self.assertNotIn("capacity", self.client.get(path).json)
        with patch.dict(catalog.INVENTORY_RULES, max_stacks=3):
            self.assertEqual(self.client.get(path).json["capacity"], {"max_stacks": 3})
        with patch.dict(catalog.INVENTORY_RULES, max_weight=10):
            self.assertEqual(self.client.get(path).json["capacity"], {"weight": 0, "max_weight": 10})
        self.assertEqual(self.client.get(self.url + "/bank").json["capacity"], {"max_stacks": 5})
        other = main.app.test_client()
        other.post("/api/v1/auth/register", json={"username": "visitor", "password": "test-pass"})
        for resource in (path, self.url + "/bank"):
            self.assertEqual(other.get(resource).status_code, 404)
        with patch.dict(catalog.BANK_RULES, access_location_ids={"river"}):
            self.assertEqual(self.client.get(self.url + "/bank").status_code, 409)
        for table in ("game_states", "character_wallets", "inventory_stacks", "game_logs"):
            self.assertFalse(self.rows(f"SELECT * FROM {table}"))

    @patch.dict(catalog.INVENTORY_RULES, max_stacks=5, max_weight=20)
    @patch.dict(catalog.ITEM_WEIGHTS, {"test-mail": 4, "test-shield": 1, "silver-scrap": 2, "trail-ration": 0})
    def test_capacity_summary_counts_unloaded_stacks_and_equipment_once(self):
        armor = self.state()["inventory"][0]
        self.act("equipment.equip", {"slot_id": "armor", "stack_id": armor["id"]})
        self.seed("silver-scrap", 2, {"batch": 1})
        self.seed("silver-scrap", 3, {"batch": 2})
        self.seed("trail-ration", 50)
        path = self.url + "/inventory"
        first = self.client.get(path + "?limit=1").json
        self.assertEqual(len(first["inventory"]), 1)
        self.assertEqual(first["total_stacks"], 5)
        self.assertEqual(first["capacity"], {"max_stacks": 5, "weight": 15, "max_weight": 20})
        self.assertEqual(first["capacity"], self.client.get(path).json["capacity"])
        more = self.client.get(path, query_string={"after": first["next_cursor"]}).json
        self.assertNotIn("capacity", more)
        self.assertEqual(more["state_version"], first["state_version"])

    @patch.dict(catalog.INVENTORY_RULES, max_stacks=2, max_weight=8)
    @patch.dict(catalog.ITEM_WEIGHTS, {"silver-scrap": 2, "trail-ration": 2})
    def test_capacity_summary_tracks_transfers_merges_and_rejected_actions(self):
        catalog.INITIAL_ASSETS["items"] = {"silver-scrap": 3, "trail-ration": 1}
        catalog.BANK_RULES.update(max_stacks=1, max_weight=4)
        scrap, ration = self.state()["inventory"]
        deposit = {"stack_id": scrap["id"], "quantity": 1}

        def usage():
            result = []
            for container in ("inventory", "bank"):
                page = self.client.get(self.url + "/" + container).json
                result.append((page["total_stacks"], page["capacity"]["weight"], page["state_version"]))
            return result

        self.assertEqual(usage(), [(2, 8, 1), (0, 0, 1)])
        receipt = self.act("bank.deposit", deposit)
        self.assertEqual(self.act("bank.deposit", deposit), receipt)
        self.assertEqual(usage(), [(2, 6, 2), (1, 2, 2)])
        self.act("bank.deposit", {"stack_id": ration["id"], "quantity": 1}, 2, error="CAPACITY_EXCEEDED")
        self.act("bank.deposit", deposit, 2)
        self.assertEqual(usage(), [(2, 4, 3), (1, 4, 3)])
        self.act("bank.deposit", deposit, 3, error="CAPACITY_EXCEEDED")
        self.act("bank.deposit", {**deposit, "weight": 0}, 3, error="VALIDATION_FAILED")
        bank_stack = self.client.get(self.url + "/bank").json["bank"][0]
        withdraw = {"stack_id": bank_stack["id"], "quantity": 2}
        with patch.dict(catalog.INVENTORY_RULES, max_weight=7):
            self.act("bank.withdraw", withdraw, 3, error="CAPACITY_EXCEEDED")
        self.assertEqual(usage(), [(2, 4, 3), (1, 4, 3)])
        self.act("bank.withdraw", withdraw, 3)
        self.assertEqual(usage(), [(2, 8, 4), (0, 0, 4)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM game_logs"), [(3,)])

    def test_capacity_summary_missing_weights_do_not_hide_items_or_allow_credits(self):
        catalog.INITIAL_ASSETS["items"] = {"trail-ration": 1}
        first = self.state()
        path = self.url + "/inventory"
        with patch.dict(catalog.INVENTORY_RULES, max_stacks=0):
            self.assertEqual(self.client.get(path).json["capacity"], {"unavailable": True})
            self.act("shop.buy", BUY, error="INTERNAL_ERROR")
        with patch.dict(catalog.INVENTORY_RULES, max_weight=10), patch.dict(catalog.ITEM_WEIGHTS, {"silver-scrap": 2}):
            for invalid in (None, -1, True, "2"):
                with self.subTest(invalid=invalid), patch.dict(catalog.ITEM_WEIGHTS, {"trail-ration": invalid}):
                    page = self.client.get(path).json
                    self.assertEqual(page["capacity"], {"max_weight": 10, "weight": None})
                    self.assertEqual(page["inventory"], first["inventory"])
                    self.act("shop.buy", BUY, error="INTERNAL_ERROR")
            self.assertEqual(self.state(), first)
            self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger"), [(125,)])
            self.act("inventory.drop", {"stack_id": first["inventory"][0]["id"], "quantity": 1})
            self.assertEqual(self.client.get(path).json["capacity"]["weight"], 0)

    def test_capacity_summary_preserves_large_values_and_reports_existing_overload(self):
        amount = 2**63 - 1
        catalog.INITIAL_ASSETS["items"] = {"trail-ration": amount}
        stack = self.state()["inventory"][0]
        with patch.dict(catalog.INVENTORY_RULES, max_stacks=amount, max_weight=amount), \
                patch.dict(catalog.ITEM_WEIGHTS, {"trail-ration": 2}):
            path = self.url + "/inventory"
            capacity = self.client.get(path).json["capacity"]
            self.assertEqual(capacity["weight"], 2 * amount)
            self.assertEqual(capacity["weight_text"], str(2 * amount))
            self.assertEqual(capacity["max_weight_text"], str(amount))
            self.assertEqual(capacity["max_stacks_text"], str(amount))
            self.act("inventory.drop", {"stack_id": stack["id"], "quantity": amount - 1})
            after = self.client.get(path).json["capacity"]
            self.assertEqual(after["weight"], 2)
            self.assertNotIn("weight_text", after)

    def test_weight_limit_on_merge_bank_restriction_and_withdraw_capacity(self):
        self.state()
        self.seed("silver-scrap", 1)
        with patch.dict(catalog.ITEM_WEIGHTS, {"test-mail": 1, "test-shield": 1, "silver-scrap": 2}):
            with patch.dict(catalog.INVENTORY_RULES, max_weight=7):
                self.act("shop.buy", BUY, error="CAPACITY_EXCEEDED")
        stack_id = self.state()["inventory"][-1]["id"]
        selection = {"stack_id": stack_id, "quantity": 1}
        with patch.dict(catalog.BANK_RULES, blocked_item_ids={"silver-scrap"}):
            self.act("bank.deposit", selection, error="ACTION_NOT_ALLOWED")
        self.act("bank.deposit", selection)
        with patch.dict(catalog.INVENTORY_RULES, max_stacks=2):
            self.act("bank.withdraw", selection, 2, error="CAPACITY_EXCEEDED")
        self.act("inventory.move", {**selection, "container_id": "inventory"}, 2)
        self.assertEqual(self.state()["inventory"][-1]["id"], stack_id)

    def test_log_failure_rolls_back_equipment_and_shop_and_allows_same_key_retry(self):
        before = self.state()
        payload = {"slot_id": "armor", "stack_id": before["inventory"][0]["id"]}
        with patch.object(game_service, "_write_action_log", side_effect=RuntimeError("test rollback")):
            for name, body in (("equipment.equip", payload), ("shop.buy", BUY)):
                with self.assertRaises(RuntimeError):
                    self.act(name, body)
                self.assertEqual(self.state(), before)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM inventory_grant_events"), [(2,)])
        self.assertFalse(self.rows("SELECT * FROM shop_purchases"))
        self.assertFalse(self.rows("SELECT * FROM game_action_requests"))
        self.act("shop.buy", BUY)

    def test_two_characters_compete_for_last_stock(self):
        other = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]
        catalog.SHOP_OFFERS["scrap"]["stock"] = 2
        gate = threading.Barrier(2)
        body = {"action": "shop.buy", "payload": BUY, "expected_state_version": 1}

        def attempt(character):
            with closing(main.connect_db()) as connection:
                gate.wait(timeout=5)
                try:
                    game_service.execute_action(connection, character["id"], character["owner_id"], body, "purchase")
                    return "ok"
                except game_service.GameActionError as error:
                    return error.code

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(attempt, (self.character, other)))
        self.assertCountEqual(results, ["ok", "ACTION_NOT_ALLOWED"])
        self.assertEqual(self.rows("SELECT SUM(quantity) FROM shop_purchases"), [(2,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM game_logs"), [(1,)])
        self.assertEqual(self.rows("SELECT SUM(quantity) FROM inventory_stacks WHERE item_id='silver-scrap'"), [(2,)])
