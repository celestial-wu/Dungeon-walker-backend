"""Integration tests for the transactional game action pipeline."""

from __future__ import annotations

import sqlite3
import math
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import game_service
from game_catalog import ADVENTURE_RULES, INVENTORY_RULES
import main
from currency_service import apply_currency_delta
from game_catalog import BANK_RULES, EXPLORATION_CURRENCY_REWARDS, EXPLORATION_ITEM_REWARDS, ITEM_CATALOG, ITEM_USE_RULES
from game_state import serialize_item_catalog
from inventory_service import grant_inventory_item


CLUE_REWARDS = {("camp", "useful_clue"): {"item_id": "field-notes", "quantity": 2}}
CURRENCY_REWARDS = {("camp", "useful_clue"): {"delta_copper": 25}}
POTION_RULES = {"healing-potion": {"heal_hp": 3}}


def use_item(stack_id, version=1, **fields):
    return {
        "action": "inventory.use",
        "expected_state_version": version,
        "payload": {"stack_id": stack_id, "quantity": 1, **fields},
    }


def explore_camp(version=1, **fields):
    return {
        "action": "exploration.start",
        "expected_state_version": version,
        "payload": {"location_id": "camp", **fields},
    }


def valid_payload():
    return {
        "owner_id": "ignored-after-login",
        "name": "河岸行者",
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


class ItemCatalogTest(unittest.TestCase):
    @patch.dict(EXPLORATION_ITEM_REWARDS, CLUE_REWARDS, clear=True)
    def test_exploration_item_requires_both_location_and_result(self):
        with patch.object(game_service, "deliver_loot") as grant:
            for location, result in (("river", "useful_clue"), ("camp", "quiet_search")):
                reward = game_service._grant_exploration_item(None, "character", location, result, "event")
                self.assertIsNone(reward)
            grant.assert_not_called()

    def test_item_catalog_exposes_only_display_fields(self):
        definition = {"name": "样品", "type": "材料", "price": 123, "effect": "private"}
        with patch.dict(ITEM_CATALOG, {"sample": definition}, clear=True):
            catalog = serialize_item_catalog()
        self.assertEqual(catalog["items"], {"sample": {"name": "样品", "type": "材料"}})


@patch.dict(ADVENTURE_RULES, exploration_seconds=0)
class GameActionTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.old_database = main.app.config["DATABASE"]
        self.old_random_source = main.app.config.get("GAME_RANDOM_SOURCE")
        self.path = Path(self.directory.name) / "game-actions.sqlite3"
        main.app.config.update(TESTING=True, DATABASE=str(self.path))
        main.init_db()
        self.client = main.app.test_client()
        self.client.post("/api/v1/auth/register", json={"username": "adventurer", "password": "test-pass"})
        response = self.client.post("/api/v1/characters", json=valid_payload())
        self.character_id = response.json["character"]["id"]
        self.inventory_url = f"/api/v1/game/{self.character_id}/inventory"

    def tearDown(self):
        main.app.config["DATABASE"] = self.old_database
        if self.old_random_source is None:
            main.app.config.pop("GAME_RANDOM_SOURCE", None)
        else:
            main.app.config["GAME_RANDOM_SOURCE"] = self.old_random_source
        self.directory.cleanup()

    def get_state(self):
        response = self.client.get(f"/api/v1/game/{self.character_id}/state")
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def post_action(self, body, key, token=None):
        headers = {"Idempotency-Key": key}
        if token:
            headers["X-CSRF-Token"] = token
        return self.client.post(
            f"/api/v1/game/{self.character_id}/actions",
            json=body,
            headers=headers,
        )

    def seed_inventory(self, item_id="old-coin", quantity=3, event_id="seed-inventory"):
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            result = grant_inventory_item(connection, self.character_id, item_id, quantity, event_id)
            connection.commit()
        return result

    def get_bank(self):
        return self.client.get(f"/api/v1/game/{self.character_id}/bank")

    @patch.dict(BANK_RULES, {"access_location_ids": {"camp"}, "max_stacks": 2}, clear=True)
    def test_bank_deposit_withdraw_and_read_are_atomic_and_idempotent(self):
        self.get_state()
        seeded = self.seed_inventory(quantity=3)
        token = self.get_state()["csrf_token"]
        self.assertEqual(self.get_bank().json, {
            "state_version": 1,
            "container_id": "bank",
            "total_stacks": 0,
            "capacity": {"max_stacks": 2},
            "bank": [],
        })

        deposit = self.post_action(
            {
                "action": "bank.deposit",
                "expected_state_version": 1,
                "payload": {"stack_id": seeded["stack_id"], "quantity": 2},
            },
            "bank-deposit-1",
            token,
        )
        self.assertEqual(deposit.status_code, 200, deposit.json)
        self.assertEqual(deposit.json["result"]["quantity_moved"], 2)
        self.assertEqual(deposit.json["state_version"], 2)
        bank = self.get_bank()
        self.assertEqual(bank.status_code, 200, bank.json)
        self.assertEqual(bank.json["bank"][0]["quantity"], 2)
        self.assertEqual(self.client.get(self.inventory_url).json["inventory"][0]["quantity"], 1)

        replay = self.post_action(
            {
                "action": "bank.deposit",
                "expected_state_version": 1,
                "payload": {"stack_id": seeded["stack_id"], "quantity": 2},
            },
            "bank-deposit-1",
            token,
        )
        self.assertEqual(replay.json, deposit.json)

        bank_stack_id = bank.json["bank"][0]["id"]
        withdraw = self.post_action(
            {
                "action": "bank.withdraw",
                "expected_state_version": 2,
                "payload": {"stack_id": bank_stack_id, "quantity": 1},
            },
            "bank-withdraw-1",
            token,
        )
        self.assertEqual(withdraw.status_code, 200, withdraw.json)
        self.assertEqual(withdraw.json["result"]["destination_quantity_after"], 2)
        self.assertEqual(self.get_bank().json["bank"][0]["quantity"], 1)
        self.assertEqual(self.client.get(self.inventory_url).json["inventory"][0]["quantity"], 2)
        self.assertEqual(len(self.get_state()["logs"]), 2)

    @patch.dict(BANK_RULES, {"access_location_ids": {"camp"}, "max_stacks": 1}, clear=True)
    @patch.dict(INVENTORY_RULES, clear=True)
    def test_bank_whole_stack_round_trip_preserves_display_and_exact_quantity(self):
        amount = 2**63 - 1
        self.seed_inventory("field-notes", amount)
        token = self.get_state()["csrf_token"]
        item = self.client.get(self.inventory_url).json["inventory"][0]
        for version, action, target in ((1, "bank.deposit", "bank"), (2, "bank.withdraw", "inventory")):
            with self.subTest(action=action):
                response = self.post_action({
                    "action": action,
                    "expected_state_version": version,
                    "payload": {"stack_id": item["id"], "quantity": int(item["quantity_text"])},
                }, action, token)
                self.assertEqual(response.status_code, 200, response.json)
                bank = self.get_bank().json
                bag = self.client.get(self.inventory_url).json
                self.assertEqual(bank["state_version"], version + 1)
                self.assertEqual(bag["state_version"], version + 1)
                self.assertEqual(bank["total_stacks"] + bag["total_stacks"], 1)
                item = (bank if target == "bank" else bag)[target][0]
                self.assertEqual(item["container_id"], target)
                self.assertEqual(item["display"], serialize_item_catalog()["items"]["field-notes"])
                self.assertEqual(item["quantity_text"], str(amount))
                self.assertEqual(item["quantity"], amount)

    @patch.dict(BANK_RULES, {"access_location_ids": {"camp"}, "max_stacks": 1}, clear=True)
    def test_bank_transfer_invalidates_old_inventory_page_and_action(self):
        token = self.get_state()["csrf_token"]
        self.seed_inventory("old-coin", 3, "coins")
        self.seed_inventory("trail-ration", 1, "rations")
        first = self.client.get(self.inventory_url + "?limit=1").json
        action = {
            "action": "bank.deposit",
            "expected_state_version": first["state_version"],
            "payload": {"stack_id": first["inventory"][0]["id"], "quantity": 2},
        }
        result = self.post_action(action, "first-tab", token)
        self.assertEqual(result.status_code, 200, result.json)
        stale_page = self.client.get(self.inventory_url, query_string={"after": first["next_cursor"]})
        stale_action = self.post_action(action, "second-tab", token)
        for response in (stale_page, stale_action):
            self.assertEqual(response.status_code, 409, response.json)
            self.assertEqual(response.json["error"]["code"], "STATE_VERSION_CONFLICT")
        bank = self.get_bank().json
        bag = self.client.get(self.inventory_url).json
        self.assertEqual(bank["state_version"], bag["state_version"])
        self.assertEqual(bank["bank"][0]["quantity"], 2)
        self.assertEqual(bag["inventory"][0]["quantity"], 1)
        self.assertEqual(len(self.get_state()["logs"]), 1)

    @patch.dict(BANK_RULES, {"access_location_ids": {"camp"}, "max_stacks": 1}, clear=True)
    def test_bank_capacity_and_invalid_requests_leave_assets_unchanged(self):
        self.get_state()
        first = self.seed_inventory("old-coin", 1, "seed-first")
        second = self.seed_inventory("trail-ration", 1, "seed-second")
        token = self.get_state()["csrf_token"]
        deposit = self.post_action(
            {
                "action": "bank.deposit",
                "expected_state_version": 1,
                "payload": {"stack_id": first["stack_id"], "quantity": 1},
            },
            "bank-capacity-first",
            token,
        )
        self.assertEqual(deposit.status_code, 200, deposit.json)
        before = self.get_state()
        blocked = self.post_action(
            {
                "action": "bank.deposit",
                "expected_state_version": 2,
                "payload": {"stack_id": second["stack_id"], "quantity": 1},
            },
            "bank-capacity-second",
            token,
        )
        self.assertEqual(blocked.status_code, 422, blocked.json)
        self.assertEqual(blocked.json["error"]["code"], "CAPACITY_EXCEEDED")
        self.assertEqual(self.get_state(), before)

        invalid = self.post_action(
            {
                "action": "bank.withdraw",
                "expected_state_version": 2,
                "payload": {"stack_id": "missing", "quantity": 1, "item_id": "old-coin"},
            },
            "bank-invalid",
            token,
        )
        self.assertEqual(invalid.status_code, 422, invalid.json)
        self.assertEqual(invalid.json["error"]["code"], "VALIDATION_FAILED")
        self.assertEqual(self.get_state(), before)

    @patch.dict(BANK_RULES, {"access_location_ids": set(), "max_stacks": None}, clear=True)
    def test_bank_is_disabled_until_access_and_capacity_are_configured(self):
        self.get_state()
        response = self.get_bank()
        self.assertEqual(response.status_code, 409, response.json)
        self.assertEqual(response.json["error"]["code"], "ACTION_NOT_ALLOWED")

    def test_action_requires_csrf_token(self):
        state = self.get_state()
        response = self.post_action(
            {"action": "tactic.set", "expected_state_version": state["state"]["version"], "payload": {"tactic_id": "aggressive"}},
            "csrf-required",
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json["error"]["code"], "CSRF_FAILED")

    def test_state_requires_login_and_owner_before_initializing(self):
        anonymous = main.app.test_client().get(
            f"/api/v1/game/{self.character_id}/state"
        )
        self.assertEqual(anonymous.status_code, 401)
        self.assertEqual(anonymous.json["error"]["code"], "AUTH_REQUIRED")

        other_client = main.app.test_client()
        registration = other_client.post(
            "/api/v1/auth/register",
            json={"username": "other_adventurer", "password": "test-pass"},
        )
        self.assertEqual(registration.status_code, 201, registration.json)
        forbidden = other_client.get(
            f"/api/v1/game/{self.character_id}/state"
        )
        self.assertEqual(forbidden.status_code, 404)
        self.assertEqual(forbidden.json["error"]["code"], "CHARACTER_NOT_FOUND")

        with sqlite3.connect(self.path) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM game_states WHERE character_id = ?",
                    (self.character_id,),
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM character_wallets WHERE character_id = ?",
                    (self.character_id,),
                ).fetchone()[0],
                0,
            )

    def test_concurrent_first_state_reads_create_one_state_and_wallet(self):
        barrier = threading.Barrier(2)

        def read_state_concurrently():
            client = main.app.test_client()
            login = client.post(
                "/api/v1/auth/login",
                json={"username": "adventurer", "password": "test-pass"},
            )
            if login.status_code != 200:
                return login.status_code, login.json
            barrier.wait(timeout=5)
            response = client.get(
                f"/api/v1/game/{self.character_id}/state"
            )
            return response.status_code, response.json

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: read_state_concurrently(), range(2)))

        for status, body in results:
            self.assertEqual(status, 200, body)
            self.assertEqual(body["state"]["version"], 1)
            self.assertEqual(body["state"]["currency"]["copper_total"], 0)

        with sqlite3.connect(self.path) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM game_states WHERE character_id = ?",
                    (self.character_id,),
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM character_wallets WHERE character_id = ?",
                    (self.character_id,),
                ).fetchone()[0],
                1,
            )

    def test_action_is_idempotent_and_writes_one_log(self):
        state = self.get_state()
        body = {
            "action": "tactic.set",
            "expected_state_version": state["state"]["version"],
            "payload": {"tactic_id": "aggressive"},
        }
        token = state["csrf_token"]
        first = self.post_action(body, "tactic-action-1", token)
        replay = self.post_action(body, "tactic-action-1", token)
        self.assertEqual(first.status_code, 200, first.json)
        self.assertEqual(replay.status_code, 200, replay.json)
        self.assertEqual(replay.json, first.json)
        self.assertEqual(first.json["state_version"], 2)
        self.assertEqual(first.json["result"]["tactic_id"], "aggressive")

        current = self.get_state()
        self.assertEqual(current["state"]["version"], 2)
        self.assertEqual(current["state"]["tactic_id"], "aggressive")
        self.assertEqual(len(current["logs"]), 1)

        with sqlite3.connect(self.path) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM game_action_requests").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM game_logs").fetchone()[0], 1)

    def test_item_catalog_is_read_only_before_first_state(self):
        url = f"/api/v1/game/{self.character_id}/item-catalog"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["catalog_version"], "river-1")
        self.assertEqual(response.json["items"], {
            "old-coin": {"name": "旧铜币", "type": "材料"},
            "healing-potion": {"name": "治疗药水", "type": "消耗品"},
            "trail-ration": {"name": "旅途口粮", "type": "消耗品"},
            "silver-scrap": {"name": "银质碎片", "type": "材料"},
            "field-notes": {"name": "残页线索", "type": "任务物品"},
            "blue-reed": {"name": "蓝芦", "type": "材料"},
            "gauze": {"name": "净布", "type": "材料"},
            "reed-wrap": {"name": "蓝芦敷料", "type": "消耗品"},
        })
        self.assertEqual(self.client.get(url).json, response.json)
        self.assertEqual(self.client.get(url + "?price=1").status_code, 422)
        with closing(main.connect_db()) as connection:
            for table in ("game_states", "character_wallets", "inventory_stacks", "game_logs", "game_action_requests"):
                self.assertEqual(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_item_catalog_requires_login_and_character_ownership(self):
        url = f"/api/v1/game/{self.character_id}/item-catalog"
        other = main.app.test_client()
        self.assertEqual(other.get(url).status_code, 401)
        other.post("/api/v1/auth/register", json={"username": "other_reader", "password": "test-pass"})
        forbidden = other.get(url)
        self.assertEqual(forbidden.status_code, 404)
        self.assertEqual(forbidden.json["error"]["code"], "CHARACTER_NOT_FOUND")
        self.assertEqual(self.client.get("/api/v1/game/missing/item-catalog").status_code, 404)

    def test_inventory_and_state_use_item_catalog_and_preserve_unknown_ids(self):
        metadata = {"name": "自定义名称", "type": "自定义类别"}
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            grant_inventory_item(connection, self.character_id, "trail-ration", 3, "ration", metadata)
            grant_inventory_item(connection, self.character_id, "legacy-item", 2, "legacy", metadata)
            connection.commit()

        full = self.get_state()["state"]["inventory"]
        first = self.client.get(self.inventory_url + "?limit=1").json
        second = self.client.get(self.inventory_url, query_string={"after": first["next_cursor"]}).json
        self.assertEqual(first["inventory"] + second["inventory"], full)
        self.assertEqual(full[0]["display"], {"name": "旅途口粮", "type": "消耗品"})
        self.assertEqual(full[0]["metadata"], metadata)
        self.assertEqual(full[0]["quantity"], 3)
        self.assertEqual(full[1]["item_id"], "legacy-item")
        self.assertNotIn("display", full[1])

    def test_inventory_read_before_first_state_has_no_side_effects(self):
        response = self.client.get(self.inventory_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {
            "state_version": 1, "currency": {"copper_total": 0}, "total_stacks": 0,
            "capacity": {"max_stacks": 20, "max_weight": 60, "weight": 0},
            "inventory": [], "has_more": False, "next_cursor": None,
        })
        with closing(main.connect_db()) as connection:
            for table in ("game_states", "character_wallets", "game_logs", "game_action_requests"):
                self.assertEqual(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_inventory_pages_match_full_state_with_tied_slots_and_gaps(self):
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            apply_currency_delta(connection, self.character_id, 42, "test", "coins")
            for index in range(4):
                grant_inventory_item(
                    connection, self.character_id, "herb", index + 1, f"grant-{index}", {"grade": index},
                )
            connection.execute("UPDATE inventory_stacks SET slot_index = 7 WHERE slot_index < 3")
            connection.commit()

        full = self.get_state()
        expected = full["state"]["inventory"]
        self.assertEqual([row["slot_index"] for row in expected], [3, 7, 7, 7])
        self.assertEqual([r["id"] for r in expected[1:]], sorted(r["id"] for r in expected[1:]))
        first = self.client.get(self.inventory_url, query_string={"limit": 2}).json
        self.assertEqual(first["currency"], {"copper_total": 42})
        self.assertEqual(first["total_stacks"], 4)
        self.assertTrue(first["has_more"])
        self.assertEqual(first["inventory"], expected[:2])
        second = self.client.get(
            self.inventory_url, query_string={"limit": 2, "after": first["next_cursor"]},
        ).json
        self.assertEqual(second["total_stacks"], 4)
        self.assertEqual(second["inventory"], expected[2:])
        self.assertFalse(second["has_more"])
        self.assertIsNone(second["next_cursor"])
        self.assertEqual(self.get_state(), full)

    @patch.dict(INVENTORY_RULES, clear=True)
    def test_inventory_default_and_maximum_page_size(self):
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            for index in range(101):
                grant_inventory_item(connection, self.character_id, f"item-{index}", 1, f"event-{index}")
            connection.commit()
        for suffix, size in (("", 50), ("?limit=100", 100)):
            with self.subTest(size=size):
                page = self.client.get(self.inventory_url + suffix).json
                self.assertEqual(len(page["inventory"]), size)
                self.assertEqual(page["total_stacks"], 101)
                self.assertTrue(page["has_more"])
                self.assertIsNotNone(page["next_cursor"])

    @patch.dict(INVENTORY_RULES, clear=True)
    def test_inventory_preserves_exact_large_quantities_for_browsers(self):
        amount = 2**63 - 1
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            grant_inventory_item(connection, self.character_id, "ore", amount, "grant-ore")
            apply_currency_delta(connection, self.character_id, amount, "test", "large-balance")
            connection.commit()
        for view in (self.client.get(self.inventory_url).json, self.get_state()["state"]):
            self.assertEqual(view["currency"]["copper_total"], amount)
            self.assertEqual(view["currency"]["copper_total_text"], str(amount))
            self.assertEqual(view["inventory"][0]["quantity"], amount)
            self.assertEqual(view["inventory"][0]["quantity_text"], str(amount))

    def test_inventory_disallows_other_accounts_characters_and_containers(self):
        anonymous = main.app.test_client()
        self.assertEqual(anonymous.get(self.inventory_url).status_code, 401)
        other = main.app.test_client()
        other.post("/api/v1/auth/register", json={"username": "other_user", "password": "test-pass"})
        other_id = other.post("/api/v1/characters", json=valid_payload()).json["character"]["id"]
        forbidden = other.get(self.inventory_url)
        self.assertEqual(forbidden.status_code, 404)
        self.assertEqual(forbidden.json["error"]["code"], "CHARACTER_NOT_FOUND")
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            outside = grant_inventory_item(connection, other_id, "other", 2, "other-grant")
            bank = grant_inventory_item(connection, self.character_id, "bank", 1, "bank-grant")
            connection.execute("UPDATE inventory_stacks SET container_id = 'bank' WHERE id = ?", (bank["stack_id"],))
            connection.commit()
        page = self.client.get(self.inventory_url).json
        self.assertEqual(page["total_stacks"], 0)
        self.assertEqual(page["inventory"], [])
        for stack in (outside, bank):
            response = self.client.get(self.inventory_url, query_string={"after": "1:" + stack["stack_id"]})
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json["error"]["code"], "VALIDATION_FAILED")

    def test_inventory_rejects_invalid_query_parameters(self):
        for query in (
            "limit=0", "limit=-1", "limit=101", "limit=2.0", "limit=1&limit=2",
            "after=", "after=missing", "after=1:missing", "after=1:" + "x" * 129,
            "after=1:a&after=1:b", "container_id=bank",
        ):
            with self.subTest(query=query):
                response = self.client.get(f"{self.inventory_url}?{query}")
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json["error"]["code"], "VALIDATION_FAILED")

    def test_inventory_cursor_expires_on_sort_and_drop(self):
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            left = grant_inventory_item(connection, self.character_id, "a", 1, "event-a")["stack_id"]
            right = grant_inventory_item(connection, self.character_id, "b", 1, "event-b")["stack_id"]
            connection.commit()
        token = self.get_state()["csrf_token"]
        for action, payload in (
            ("inventory.sort", {"stack_ids": [right, left]}),
            ("inventory.drop", {"stack_id": right, "quantity": 1}),
        ):
            first = self.client.get(self.inventory_url + "?limit=1").json
            result = self.post_action(
                {"action": action, "expected_state_version": first["state_version"], "payload": payload},
                action, token,
            )
            self.assertEqual(result.status_code, 200, result.json)
            stale = self.client.get(self.inventory_url, query_string={"after": first["next_cursor"]})
            self.assertEqual(stale.status_code, 409)
            self.assertEqual(stale.json["error"]["code"], "STATE_VERSION_CONFLICT")
            fresh = self.client.get(self.inventory_url).json
            self.assertEqual(fresh["state_version"], result.json["state_version"])
            self.assertEqual(fresh["inventory"], self.get_state()["state"]["inventory"])

    def test_state_can_skip_inventory_without_changing_other_fields(self):
        url = f"/api/v1/game/{self.character_id}/state"
        for invalid in ("include_inventory=false", "include_inventory=1&include_inventory=0"):
            self.assertEqual(self.client.get(f"{url}?{invalid}").status_code, 422)
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            grant_inventory_item(connection, self.character_id, "herb", 3, "grant")
            connection.commit()
        full = self.get_state()
        self.assertEqual(self.client.get(url + "?include_inventory=1").json, full)
        self.assertEqual(len(full["state"].pop("inventory")), 1)
        with patch("game_routes.load_inventory_stacks", side_effect=AssertionError("unnecessary query")):
            self.assertEqual(self.client.get(url + "?include_inventory=0").json, full)

    def test_inventory_sort_persists_order_and_is_idempotent(self):
        initial = self.get_state()
        with sqlite3.connect(self.path) as connection:
            connection.executemany(
                """
                INSERT INTO inventory_stacks
                (id, character_id, container_id, item_id, quantity, slot_index, created_at, updated_at)
                VALUES (?, ?, 'inventory', ?, ?, ?, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')
                """,
                [
                    ("stack-ration", self.character_id, "trail-ration", 2, 0),
                    ("stack-notes", self.character_id, "field-notes", 1, 1),
                    ("stack-coin", self.character_id, "old-coin", 3, 2),
                ],
            )

        current = self.get_state()
        self.assertEqual(
            [stack["id"] for stack in current["state"]["inventory"]],
            ["stack-ration", "stack-notes", "stack-coin"],
        )
        body = {
            "action": "inventory.sort",
            "expected_state_version": initial["state"]["version"],
            "payload": {"stack_ids": ["stack-coin", "stack-ration", "stack-notes"]},
        }
        first = self.post_action(body, "inventory-sort-1", current["csrf_token"])
        replay = self.post_action(body, "inventory-sort-1", current["csrf_token"])
        self.assertEqual(first.status_code, 200, first.json)
        self.assertEqual(replay.status_code, 200, replay.json)
        self.assertEqual(replay.json, first.json)
        self.assertEqual(first.json["state_version"], 2)

        refreshed = self.get_state()
        self.assertEqual(
            [stack["id"] for stack in refreshed["state"]["inventory"]],
            ["stack-coin", "stack-ration", "stack-notes"],
        )
        self.assertEqual(refreshed["state"]["version"], 2)
        self.assertEqual(len(refreshed["logs"]), 1)

    def test_inventory_sort_rejects_stack_ids_outside_current_inventory(self):
        state = self.get_state()
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                """
                INSERT INTO inventory_stacks
                (id, character_id, item_id, quantity, created_at, updated_at)
                VALUES ('stack-owned', ?, 'trail-ration', 1, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')
                """,
                (self.character_id,),
            )
        response = self.post_action(
            {
                "action": "inventory.sort",
                "expected_state_version": state["state"]["version"],
                "payload": {"stack_ids": ["stack-owned", "stack-from-another-character"]},
            },
            "inventory-sort-invalid-1",
            state["csrf_token"],
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json["error"]["code"], "VALIDATION_FAILED")
        refreshed = self.get_state()
        self.assertEqual(refreshed["state"]["version"], 1)
        self.assertEqual([stack["id"] for stack in refreshed["state"]["inventory"]], ["stack-owned"])
        self.assertEqual(refreshed["logs"], [])

    @patch.dict(BANK_RULES, {"access_location_ids": {"camp"}, "max_stacks": 1}, clear=True)
    @patch.dict(INVENTORY_RULES, clear=True)
    def test_inventory_sort_requires_all_pages_and_leaves_bank_and_items_intact(self):
        token = self.get_state()["csrf_token"]
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            for index in range(21):
                grant_inventory_item(connection, self.character_id, "ore", index + 1, f"ore-{index}", {"grade": index})
            connection.commit()
        bank_id = self.seed_inventory("field-notes")["stack_id"]
        deposit = self.post_action({
            "action": "bank.deposit", "expected_state_version": 1,
            "payload": {"stack_id": bank_id, "quantity": 3},
        }, "bank-before-sort", token)
        self.assertEqual(deposit.status_code, 200, deposit.json)
        bank_before = self.get_bank().json["bank"]
        first = self.client.get(self.inventory_url + "?limit=20").json
        next_page = self.client.get(self.inventory_url, query_string={"after": first["next_cursor"]}).json
        stacks = first["inventory"] + next_page["inventory"]
        ids = [stack["id"] for stack in reversed(stacks)]
        self.assertEqual(len(ids), 21)

        def sort(stack_ids, key):
            return self.post_action({
                "action": "inventory.sort", "expected_state_version": first["state_version"],
                "payload": {"stack_ids": stack_ids},
            }, key, token)

        before = self.get_state()
        for index, invalid in enumerate((ids[1:], ids + [bank_id], ids[:-1] + [ids[0]])):
            rejected = sort(invalid, f"invalid-sort-{index}")
            self.assertEqual(rejected.status_code, 422, rejected.json)
            self.assertEqual(self.get_state(), before)

        response = sort(ids, "complete-sort")
        self.assertEqual(response.status_code, 200, response.json)
        after = self.client.get(self.inventory_url).json
        self.assertEqual(after["inventory"], [
            {**stack, "slot_index": index} for index, stack in enumerate(reversed(stacks))
        ])
        self.assertEqual(after["currency"], first["currency"])
        self.assertEqual(self.get_bank().json["bank"], bank_before)
        self.assertEqual(len(self.get_state()["logs"]), len(before["logs"]) + 1)

    def test_inventory_sort_unchanged_and_stale_orders_do_not_write(self):
        token = self.get_state()["csrf_token"]
        first = self.seed_inventory("trail-ration", 1, "ration")["stack_id"]
        second = self.seed_inventory("old-coin", 3, "coin")["stack_id"]
        body = {
            "action": "inventory.sort", "expected_state_version": 1,
            "payload": {"stack_ids": [first, second]},
        }
        before = self.get_state()
        unchanged = self.post_action(body, "unchanged", token)
        self.assertEqual(unchanged.status_code, 409, unchanged.json)
        self.assertEqual(unchanged.json["error"]["code"], "ACTION_NOT_ALLOWED")
        self.assertEqual(self.get_state(), before)

        dropped = self.post_action({
            "action": "inventory.drop", "expected_state_version": 1,
            "payload": {"stack_id": second, "quantity": 1},
        }, "change-quantity", token)
        self.assertEqual(dropped.status_code, 200, dropped.json)
        current = self.get_state()
        body["payload"]["stack_ids"] = [second, first]
        stale = self.post_action(body, "stale-sort", token)
        self.assertEqual(stale.status_code, 409, stale.json)
        self.assertEqual(stale.json["error"]["code"], "STATE_VERSION_CONFLICT")
        self.assertEqual(self.get_state(), current)

    def injured_with_potions(self, quantity=2):
        self.get_state()
        self.seed_inventory("healing-potion", quantity)
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "UPDATE game_states SET hp_current = hp_current - 5, hp_temporary = 2, injuries = 1 "
                "WHERE character_id = ?", (self.character_id,),
            )
        return self.get_state()

    @patch.dict(ITEM_USE_RULES, POTION_RULES, clear=True)
    def test_inventory_use_heals_once_caps_and_removes_last_item(self):
        initial = self.injured_with_potions()
        stack = initial["state"]["inventory"][0]
        maximum = initial["state"]["hp"]["maximum"]
        self.assertEqual(stack["use"], {"heal_hp": 3})
        self.assertEqual(self.client.get(self.inventory_url).json["inventory"], [stack])
        self.assertEqual(serialize_item_catalog()["items"]["healing-potion"], {"name": "治疗药水", "type": "消耗品"})

        body = use_item(stack["id"])
        first = self.post_action(body, "first", initial["csrf_token"])
        self.assertEqual(first.status_code, 200, first.json)
        self.assertEqual(first.json["state_version"], 2)
        self.assertEqual(first.json["result"], {
            "stack_id": stack["id"], "item_id": "healing-potion", "quantity_used": 1,
            "quantity_remaining": 1, "stack_removed": False,
            "hp_before": maximum - 5, "hp_after": maximum - 2, "hp_restored": 3,
            "message": "你使用了治疗药水 × 1，恢复了 3 点生命值。",
        })
        self.assertEqual(first.json["logs"][0]["detail"], {"action": "inventory.use", **first.json["result"]})
        self.assertEqual(self.post_action(body, "first", initial["csrf_token"]).json, first.json)
        current = self.get_state()
        self.assertEqual(current["state"]["inventory"], [{**stack, "quantity": 1}])
        self.assertEqual(current["state"]["hp"]["current"], maximum - 2)
        self.assertEqual(current["logs"], first.json["logs"])

        last = self.post_action(use_item(stack["id"], 2), "last", initial["csrf_token"])
        self.assertEqual(last.status_code, 200, last.json)
        self.assertTrue(last.json["result"]["stack_removed"])
        self.assertEqual(last.json["result"]["quantity_remaining"], 0)
        self.assertEqual(last.json["result"]["hp_restored"], 2)
        self.assertEqual(last.json["logs"][0]["message"], "你使用了治疗药水 × 1，恢复了 2 点生命值。")
        self.assertEqual(self.post_action(body, "first", initial["csrf_token"]).json, first.json)
        final = self.get_state()
        self.assertEqual(final["state"], {
            **initial["state"], "version": 3, "inventory": [], "hp": {**initial["state"]["hp"], "current": maximum},
        })
        self.assertEqual(len(final["logs"]), 2)

    @patch.dict(ITEM_USE_RULES, POTION_RULES, clear=True)
    def test_inventory_use_at_zero_hp_only_consumes_selected_stack_and_ignores_metadata(self):
        initial = self.injured_with_potions()
        original = initial["state"]["inventory"][0]
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("UPDATE game_states SET hp_current = 0 WHERE character_id = ?", (self.character_id,))
            selected = grant_inventory_item(
                connection, self.character_id, "healing-potion", 1, "special", {"heal_hp": 999},
            )
            connection.commit()
        preview = self.client.get(self.inventory_url).json["inventory"][1]
        self.assertEqual(preview["use"], {"heal_hp": 3})
        response = self.post_action(use_item(selected["stack_id"]), "zero", initial["csrf_token"])
        self.assertEqual(response.status_code, 200, response.json)
        current = self.get_state()["state"]
        self.assertEqual(current["hp"]["current"], 3)
        self.assertEqual(current["inventory"], [original])

    @patch.dict(ITEM_USE_RULES, POTION_RULES, clear=True)
    def test_inventory_use_full_hp_and_unconfigured_items_do_not_consume(self):
        potion = self.seed_inventory("healing-potion")["stack_id"]
        ration = self.seed_inventory("trail-ration", 1, "ration")["stack_id"]
        initial = self.get_state()
        self.assertNotIn("use", initial["state"]["inventory"][1])
        for stack_id in (potion, ration):
            response = self.post_action(use_item(stack_id), stack_id, initial["csrf_token"])
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json["error"]["code"], "ACTION_NOT_ALLOWED")
        self.assertEqual(self.get_state(), initial)

    @patch.dict(ITEM_USE_RULES, POTION_RULES, clear=True)
    def test_inventory_use_rejects_invalid_quantity_forged_effect_and_target(self):
        initial = self.injured_with_potions()
        stack_id = initial["state"]["inventory"][0]["id"]
        invalid = [{"stack_id": stack_id}, {"quantity": 1}]
        invalid.extend({"stack_id": stack_id, "quantity": value} for value in (True, -1, 0, 1.5, "1", 2, 3))
        for field in ("item_id", "target_id", "heal_hp", "hp_after", "metadata"):
            invalid.append({"stack_id": stack_id, "quantity": 1, field: "forged"})
        for index, payload in enumerate(invalid):
            with self.subTest(payload=payload):
                body = {**use_item(stack_id), "payload": payload}
                response = self.post_action(body, f"invalid-{index}", initial["csrf_token"])
                self.assertEqual(response.status_code, 422, response.json)
        self.assertEqual(self.get_state(), initial)

    @patch.dict(BANK_RULES, {"access_location_ids": {"camp"}, "max_stacks": 2}, clear=True)
    @patch.dict(ITEM_USE_RULES, POTION_RULES, clear=True)
    def test_inventory_use_requires_owned_backpack_stack(self):
        other = main.app.test_client()
        other.post("/api/v1/auth/register", json={"username": "other_user", "password": "test-pass"})
        other_id = other.post("/api/v1/characters", json=valid_payload()).json["character"]["id"]
        initial = self.injured_with_potions()
        stack_id = initial["state"]["inventory"][0]["id"]
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            foreign = grant_inventory_item(connection, other_id, "healing-potion", 1, "foreign")
            connection.execute("UPDATE inventory_stacks SET container_id = 'bank' WHERE id = ?", (stack_id,))
            connection.commit()
        bank = self.get_bank().json
        self.assertNotIn("use", bank["bank"][0])
        before = self.get_state()
        for wrong_id in (stack_id, foreign["stack_id"], "missing"):
            response = self.post_action(use_item(wrong_id), wrong_id, initial["csrf_token"])
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json["error"]["code"], "CONTENT_NOT_FOUND")
        self.assertEqual(self.get_bank().json, bank)
        self.assertEqual(self.get_state(), before)
        self.assertEqual(other.get(f"/api/v1/game/{other_id}/inventory").json["inventory"][0]["quantity"], 1)

    @patch.dict(ITEM_USE_RULES, {}, clear=True)
    def test_inventory_use_disabled_and_invalid_rules_do_not_advertise_or_settle(self):
        initial = self.injured_with_potions()
        stack = initial["state"]["inventory"][0]
        self.assertNotIn("use", stack)
        body = use_item(stack["id"])
        disabled = self.post_action(body, "disabled", initial["csrf_token"])
        self.assertEqual(disabled.status_code, 409)
        invalid = [None, {}, {"heal_hp": 3, "extra": True}]
        invalid.extend({"heal_hp": amount} for amount in (False, True, -1, 0, 1.5, "3", 2**53))
        for rule in invalid:
            with self.subTest(rule=rule), patch.dict(ITEM_USE_RULES, {"healing-potion": rule}):
                with self.assertLogs("game_service", level="ERROR"):
                    response = self.post_action(body, "invalid", initial["csrf_token"])
                self.assertEqual(response.status_code, 500)
                self.assertEqual(self.get_state(), initial)

    @patch.dict(ITEM_USE_RULES, POTION_RULES, clear=True)
    def test_inventory_use_rolls_back_on_log_failure_then_allows_retry(self):
        initial = self.injured_with_potions(1)
        body = use_item(initial["state"]["inventory"][0]["id"])
        with patch.object(game_service, "_write_action_log", side_effect=RuntimeError("log failed")):
            with self.assertRaisesRegex(RuntimeError, "log failed"):
                self.post_action(body, "retry", initial["csrf_token"])
        self.assertEqual(self.get_state(), initial)
        retry = self.post_action(body, "retry", initial["csrf_token"])
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(self.get_state()["state"]["inventory"], [])

    @patch.dict(ITEM_USE_RULES, POTION_RULES, clear=True)
    @patch.dict(INVENTORY_RULES, clear=True)
    def test_inventory_use_concurrent_requests_consume_one_and_preserve_exact_quantity(self):
        amount = 2**63 - 1
        initial = self.injured_with_potions(amount)
        body = use_item(initial["state"]["inventory"][0]["id"])
        self.assert_one_concurrent_action(body)
        current = self.get_state()
        self.assertEqual(current["state"]["hp"]["current"], initial["state"]["hp"]["current"] + 3)
        self.assertEqual(current["state"]["inventory"][0]["quantity"], amount - 1)
        self.assertEqual(current["state"]["version"], 2)
        self.assertEqual(len(current["logs"]), 1)
        self.assertEqual(current["logs"][0]["detail"]["quantity_remaining_text"], str(amount - 1))

    def test_inventory_drop_supports_partial_and_full_stack_removal_idempotently(self):
        initial = self.get_state()
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                """
                INSERT INTO inventory_stacks
                (id, character_id, container_id, item_id, quantity, slot_index, created_at, updated_at)
                VALUES (?, ?, 'inventory', ?, ?, ?, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')
                """,
                ("stack-drop", self.character_id, "trail-ration", 3, 4),
            )

        body = {
            "action": "inventory.drop",
            "expected_state_version": initial["state"]["version"],
            "payload": {"stack_id": "stack-drop", "quantity": 1},
        }
        first = self.post_action(body, "inventory-drop-1", initial["csrf_token"])
        replay = self.post_action(body, "inventory-drop-1", initial["csrf_token"])
        self.assertEqual(first.status_code, 200, first.json)
        self.assertEqual(replay.status_code, 200, replay.json)
        self.assertEqual(replay.json, first.json)
        self.assertEqual(first.json["state_version"], 2)
        self.assertEqual(first.json["result"]["quantity_dropped"], 1)
        self.assertEqual(first.json["result"]["quantity_remaining"], 2)
        self.assertFalse(first.json["result"]["stack_removed"])
        self.assertEqual(first.json["result"]["message"], "你丢弃了旅途口粮 × 1。")

        current = self.get_state()
        self.assertEqual(current["state"]["inventory"][0]["quantity"], 2)
        self.assertEqual(len(current["logs"]), 1)
        self.assertEqual(current["logs"][0]["message"], first.json["result"]["message"])

        removed = self.post_action(
            {
                "action": "inventory.drop",
                "expected_state_version": current["state"]["version"],
                "payload": {"stack_id": "stack-drop", "quantity": 2},
            },
            "inventory-drop-2",
            current["csrf_token"],
        )
        self.assertEqual(removed.status_code, 200, removed.json)
        self.assertTrue(removed.json["result"]["stack_removed"])
        self.assertEqual(removed.json["state_version"], 3)
        self.assertEqual(self.get_state()["state"]["inventory"], [])

    def test_inventory_drop_stale_confirmation_does_not_remove_more_items(self):
        token = self.get_state()["csrf_token"]
        self.seed_inventory("field-notes", 5)
        page = self.client.get(self.inventory_url).json
        body = {
            "action": "inventory.drop",
            "expected_state_version": page["state_version"],
            "payload": {"stack_id": page["inventory"][0]["id"], "quantity": 2},
        }
        first = self.post_action(body, "drop-current", token)
        self.assertEqual(first.status_code, 200, first.json)
        stale = self.post_action(body, "drop-stale", token)
        self.assertEqual(stale.status_code, 409, stale.json)
        self.assertEqual(stale.json["error"]["code"], "STATE_VERSION_CONFLICT")
        refreshed = self.client.get(self.inventory_url).json
        self.assertEqual(refreshed["state_version"], first.json["state_version"])
        self.assertEqual(refreshed["inventory"][0]["quantity"], 3)
        self.assertEqual(len(self.get_state()["logs"]), 1)

    @patch.dict(INVENTORY_RULES, clear=True)
    def test_inventory_drop_large_unknown_item_logs_exact_quantity_without_payment(self):
        token = self.get_state()["csrf_token"]
        amount = 2**63 - 1
        self.seed_inventory("unknown-item", amount)
        page = self.client.get(self.inventory_url).json
        stack = page["inventory"][0]
        response = self.post_action({
            "action": "inventory.drop",
            "expected_state_version": page["state_version"],
            "payload": {"stack_id": stack["id"], "quantity": int(stack["quantity_text"])},
        }, "drop-large", token)
        self.assertEqual(response.status_code, 200, response.json)
        refreshed = self.get_state()
        self.assertEqual(refreshed["state"]["inventory"], [])
        self.assertEqual(refreshed["state"]["currency"], page["currency"])
        self.assertEqual(refreshed["logs"][0]["message"], f"你丢弃了unknown-item × {amount}。")

    @patch.dict(BANK_RULES, {"access_location_ids": {"camp"}, "max_stacks": 1}, clear=True)
    def test_inventory_drop_cannot_remove_a_stack_moved_to_bank(self):
        token = self.get_state()["csrf_token"]
        stack = self.seed_inventory(quantity=2)
        payload = {"stack_id": stack["stack_id"], "quantity": 2}
        deposit = self.post_action({
            "action": "bank.deposit", "expected_state_version": 1, "payload": payload,
        }, "move-first", token)
        self.assertEqual(deposit.status_code, 200, deposit.json)
        before = self.get_bank().json
        self.assertEqual(before["bank"][0]["id"], stack["stack_id"])
        response = self.post_action({
            "action": "inventory.drop", "expected_state_version": before["state_version"], "payload": payload,
        }, "drop-from-bank", token)
        self.assertEqual(response.status_code, 404, response.json)
        self.assertEqual(response.json["error"]["code"], "CONTENT_NOT_FOUND")
        self.assertEqual(self.get_bank().json, before)
        self.assertEqual(len(self.get_state()["logs"]), 1)

    def test_inventory_drop_rejects_invalid_quantity_or_missing_stack_without_writes(self):
        initial = self.get_state()
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                """
                INSERT INTO inventory_stacks
                (id, character_id, container_id, item_id, quantity, created_at, updated_at)
                VALUES (?, ?, 'inventory', ?, ?, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')
                """,
                ("stack-drop-invalid", self.character_id, "field-notes", 2),
            )

        cases = [
            (
                {"stack_id": "stack-drop-invalid", "quantity": 0},
                "VALIDATION_FAILED",
            ),
            (
                {"stack_id": "stack-drop-invalid", "quantity": True},
                "VALIDATION_FAILED",
            ),
            (
                {"stack_id": "stack-drop-invalid", "quantity": 3},
                "INSUFFICIENT_ITEMS",
            ),
            (
                {"stack_id": "missing-stack", "quantity": 1},
                "CONTENT_NOT_FOUND",
            ),
            (
                {"stack_id": "stack-drop-invalid", "quantity": 1, "item_id": "forged"},
                "VALIDATION_FAILED",
            ),
        ]
        for index, (payload, error_code) in enumerate(cases):
            with self.subTest(payload=payload):
                response = self.post_action(
                    {
                        "action": "inventory.drop",
                        "expected_state_version": initial["state"]["version"],
                        "payload": payload,
                    },
                    f"inventory-drop-invalid-{index}",
                    initial["csrf_token"],
                )
                self.assertEqual(response.status_code, 422 if error_code != "CONTENT_NOT_FOUND" else 404)
                self.assertEqual(response.json["error"]["code"], error_code)

        refreshed = self.get_state()
        self.assertEqual(refreshed["state"]["version"], 1)
        self.assertEqual(refreshed["state"]["inventory"][0]["quantity"], 2)
        self.assertEqual(refreshed["logs"], [])

    def test_inventory_stack_quantity_must_be_positive(self):
        self.get_state()
        for quantity in (0, -1):
            with self.subTest(quantity=quantity):
                with self.assertRaises(sqlite3.IntegrityError):
                    with sqlite3.connect(self.path) as connection:
                        connection.execute(
                            """
                            INSERT INTO inventory_stacks
                            (id, character_id, item_id, quantity, created_at, updated_at)
                            VALUES (?, ?, ?, ?, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')
                            """,
                            (f"stack-invalid-{quantity}", self.character_id, f"item-{quantity}", quantity),
                        )

    def test_reusing_key_with_different_body_and_stale_version_are_rejected(self):
        state = self.get_state()
        token = state["csrf_token"]
        first_body = {
            "action": "tactic.set",
            "expected_state_version": 1,
            "payload": {"tactic_id": "careful"},
        }
        self.assertEqual(self.post_action(first_body, "tactic-action-2", token).status_code, 200)

        changed_body = {
            "action": "tactic.set",
            "expected_state_version": 2,
            "payload": {"tactic_id": "balanced"},
        }
        conflict = self.post_action(changed_body, "tactic-action-2", token)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json["error"]["code"], "IDEMPOTENCY_KEY_REUSED")

        stale = self.post_action(first_body, "tactic-action-3", token)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json["error"]["code"], "STATE_VERSION_CONFLICT")

    def test_rest_updates_hp_injuries_time_and_log_atomically(self):
        initial = self.get_state()
        maximum = initial["state"]["hp"]["maximum"]
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "UPDATE game_states SET hp_current = ?, injuries = 1, time_of_day = 'night' WHERE character_id = ?",
                (maximum - 3, self.character_id),
            )

        state = self.get_state()
        short = self.post_action(
            {"action": "rest.start", "expected_state_version": 1, "payload": {"kind": "short"}},
            "rest-short-1",
            state["csrf_token"],
        )
        self.assertEqual(short.status_code, 200, short.json)
        self.assertEqual(short.json["result"]["hp_restored"], max(1, math.ceil(maximum * 0.25)))
        self.assertEqual(short.json["result"]["injuries_after"], 1)
        self.assertEqual(short.json["result"]["time_of_day"], "night")

        current = self.get_state()
        long = self.post_action(
            {"action": "rest.start", "expected_state_version": current["state"]["version"], "payload": {"kind": "long"}},
            "rest-long-1",
            current["csrf_token"],
        )
        self.assertEqual(long.status_code, 200, long.json)
        self.assertEqual(long.json["result"]["hp_after"], maximum)
        self.assertEqual(long.json["result"]["injuries_after"], 0)
        self.assertEqual(long.json["result"]["time_of_day"], "day")

        final = self.get_state()
        self.assertEqual(final["state"]["hp"]["current"], maximum)
        self.assertEqual(final["state"]["injuries"], 0)
        self.assertEqual(final["state"]["time_of_day"], "day")
        self.assertEqual(len(final["logs"]), 2)

    def test_rest_is_rejected_when_no_state_change_is_needed(self):
        state = self.get_state()
        response = self.post_action(
            {"action": "rest.start", "expected_state_version": state["state"]["version"], "payload": {"kind": "short"}},
            "rest-noop-1",
            state["csrf_token"],
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json["error"]["code"], "ACTION_NOT_ALLOWED")

    def test_travel_moves_location_and_advances_time(self):
        state = self.get_state()
        response = self.post_action(
            {
                "action": "travel.move",
                "expected_state_version": state["state"]["version"],
                "payload": {"destination_id": "river"},
            },
            "travel-river-1",
            state["csrf_token"],
        )
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json["result"]["destination_id"], "river")
        self.assertEqual(response.json["result"]["travel_minutes"], 30)
        self.assertEqual(response.json["result"]["cost_copper"], 0)
        self.assertEqual(response.json["result"]["time_of_day"], "night")

        current = self.get_state()
        self.assertEqual(current["state"]["location"]["id"], "river")
        self.assertEqual(current["state"]["time_of_day"], "night")
        self.assertEqual(len(current["logs"]), 1)

    def test_travel_rejects_unknown_destination_and_level_locked_location(self):
        state = self.get_state()
        unknown = self.post_action(
            {
                "action": "travel.move",
                "expected_state_version": state["state"]["version"],
                "payload": {"destination_id": "unknown-place"},
            },
            "travel-unknown-1",
            state["csrf_token"],
        )
        self.assertEqual(unknown.status_code, 404)
        self.assertEqual(unknown.json["error"]["code"], "CONTENT_NOT_FOUND")

        locked = self.post_action(
            {
                "action": "travel.move",
                "expected_state_version": state["state"]["version"],
                "payload": {"destination_id": "tower"},
            },
            "travel-tower-1",
            state["csrf_token"],
        )
        self.assertEqual(locked.status_code, 409)
        self.assertEqual(locked.json["error"]["code"], "ACTION_NOT_ALLOWED")
        self.assertEqual(self.get_state()["state"]["version"], 1)

    @patch.dict(EXPLORATION_ITEM_REWARDS, CLUE_REWARDS, clear=True)
    def test_exploration_item_replay_and_second_grant_share_one_stack(self):
        token = self.get_state()["csrf_token"]
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.9
        first = self.post_action(explore_camp(), "first", token)
        self.assertEqual(first.status_code, 200, first.json)
        reward = first.json["result"]["item_reward"]
        self.assertEqual(reward, {
            "stack_id": reward["stack_id"], "item_id": "field-notes", "name": "残页线索",
            "quantity_granted": 2, "quantity_after": 2,
        })
        log = first.json["logs"][0]
        self.assertEqual(log["detail"]["item_reward"], reward)
        self.assertIn("获得残页线索 × 2", log["message"])
        self.assertEqual(first.json["state_version"], 2)

        second = self.post_action(explore_camp(2), "second", token)
        self.assertEqual(second.json["result"]["item_reward"], {**reward, "quantity_after": 4})
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: self.fail("replay must not roll again")
        self.assertEqual(self.post_action(explore_camp(), "first", token).json, first.json)
        conflict = self.post_action(explore_camp(3), "first", token)
        self.assertEqual(conflict.json["error"]["code"], "IDEMPOTENCY_KEY_REUSED")
        current = self.get_state()
        self.assertEqual(current["state"]["version"], 3)
        self.assertEqual(current["state"]["character"]["experience_points"], 30)
        self.assertEqual(len(current["logs"]), 2)
        self.assertEqual(len(current["state"]["inventory"]), 1)
        stack = self.client.get(self.inventory_url).json["inventory"][0]
        self.assertEqual((stack["id"], stack["quantity"]), (reward["stack_id"], 4))
        with closing(main.connect_db()) as connection:
            events = connection.execute("SELECT action_event_id FROM inventory_grant_events").fetchall()
        self.assertCountEqual([row[0] for row in events], [entry["event_id"] for entry in current["logs"]])

    @patch.dict(EXPLORATION_CURRENCY_REWARDS, CURRENCY_REWARDS, clear=True)
    def test_exploration_currency_reward_updates_wallet_ledger_and_log(self):
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.9
        token = self.get_state()["csrf_token"]
        first = self.post_action(explore_camp(), "coins-first", token)
        self.assertEqual(first.status_code, 200, first.json)
        reward = first.json["result"]["currency_reward"]
        self.assertEqual(reward, {"delta_copper": 25, "balance_after": 25})
        self.assertEqual(first.json["logs"][0]["detail"]["currency_reward"], reward)
        self.assertIn("获得铜币 × 25", first.json["result"]["message"])
        self.assertEqual(self.get_state()["state"]["currency"]["copper_total"], 25)

        with closing(main.connect_db()) as connection:
            ledger = connection.execute(
                "SELECT action_event_id, delta_copper, balance_after, reason_code "
                "FROM currency_ledger"
            ).fetchone()
        self.assertEqual(
            tuple(ledger),
            (first.json["logs"][0]["event_id"], 25, 25, "exploration.reward"),
        )

    @patch.dict(EXPLORATION_CURRENCY_REWARDS, CURRENCY_REWARDS, clear=True)
    def test_exploration_currency_reward_replay_is_idempotent(self):
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.9
        token = self.get_state()["csrf_token"]
        first = self.post_action(explore_camp(), "coins-first", token)
        second = self.post_action(explore_camp(2), "coins-second", token)
        replay = self.post_action(explore_camp(), "coins-first", token)
        self.assertEqual(first.status_code, 200, first.json)
        self.assertEqual(second.status_code, 200, second.json)
        self.assertEqual(replay.json, first.json)
        self.assertEqual(second.json["result"]["currency_reward"], {"delta_copper": 25, "balance_after": 50})
        self.assertEqual(self.get_state()["state"]["currency"]["copper_total"], 50)
        with closing(main.connect_db()) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM currency_ledger").fetchone()[0], 2)

    def test_exploration_currency_reward_invalid_rules_cannot_partially_settle(self):
        start = self.get_state()
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.9
        invalid = [{}, {"delta_copper": 0}, {"delta_copper": -1}, {"delta_copper": True},
                   {"delta_copper": 1.5}, {"delta_copper": "25"}, {"delta_copper": 2**63},
                   {"delta_copper": 1, "reason_code": "spoofed"}]
        for reward in invalid:
            with self.subTest(reward=reward), patch.dict(
                EXPLORATION_CURRENCY_REWARDS,
                {("camp", "useful_clue"): reward},
                clear=True,
            ):
                with self.assertLogs("game_service", level="ERROR"):
                    response = self.post_action(explore_camp(), "invalid-coins", start["csrf_token"])
                self.assertEqual(response.status_code, 500)
                self.assertEqual(response.json["error"]["code"], "INTERNAL_ERROR")
        self.assertEqual(self.get_state(), start)
        with closing(main.connect_db()) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM currency_ledger").fetchone()[0], 0)

    @patch.dict(EXPLORATION_CURRENCY_REWARDS, {("camp", "useful_clue"): {"delta_copper": 2**63 - 1}}, clear=True)
    def test_exploration_currency_reward_preserves_large_integer_and_rolls_back_overflow(self):
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.9
        token = self.get_state()["csrf_token"]
        first = self.post_action(explore_camp(), "coins-max", token)
        self.assertEqual(first.status_code, 200, first.json)
        reward = first.json["result"]["currency_reward"]
        maximum = str(2**63 - 1)
        self.assertEqual(reward["delta_copper_text"], maximum)
        self.assertEqual(reward["balance_after_text"], maximum)
        before = self.get_state()
        overflow = self.post_action(explore_camp(2), "coins-overflow", token)
        self.assertEqual(overflow.status_code, 422)
        self.assertEqual(overflow.json["error"]["code"], "VALIDATION_FAILED")
        self.assertEqual(self.get_state(), before)

    @patch.dict(EXPLORATION_ITEM_REWARDS, {}, clear=True)
    def test_exploration_item_unconfigured_keeps_original_settlement(self):
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.9
        result = self.post_action(explore_camp(), "no-drop", self.get_state()["csrf_token"]).json["result"]
        self.assertNotIn("item_reward", result)
        self.assertEqual(result["experience_awarded"], 15)
        self.assertEqual(self.get_state()["state"]["inventory"], [])

    @patch.dict(EXPLORATION_ITEM_REWARDS, CLUE_REWARDS, clear=True)
    def test_exploration_item_rejects_client_rewards_and_wrong_owner(self):
        start = self.get_state()
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: self.fail("invalid requests must not roll")
        for field, value in (("item_reward", {"item_id": "old-coin", "quantity": 1}),
                             ("item_id", "old-coin"), ("quantity", 1), ("result_id", "useful_clue")):
            response = self.post_action(explore_camp(**{field: value}), field, start["csrf_token"])
            self.assertEqual(response.status_code, 422)
        other = main.app.test_client()
        other.post("/api/v1/auth/register", json={"username": "outsider", "password": "test-pass"})
        other_id = other.post("/api/v1/characters", json=valid_payload()).json["character"]["id"]
        token = other.get(f"/api/v1/game/{other_id}/state").json["csrf_token"]
        denied = other.post(
            f"/api/v1/game/{self.character_id}/actions", json=explore_camp(),
            headers={"Idempotency-Key": "wrong-owner", "X-CSRF-Token": token},
        )
        self.assertEqual(denied.status_code, 404)
        self.assertEqual(self.get_state(), start)

    def test_exploration_item_invalid_rules_cannot_partially_settle(self):
        start = self.get_state()
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.9
        invalid = [{"item_id": "missing", "quantity": 1}, {}, {"item_id": "field-notes", "quantity": 1, "price": 1}]
        invalid.extend({"item_id": "field-notes", "quantity": q} for q in (0, -1, True, 1.5, "2", 2**63))
        for reward in invalid:
            with self.subTest(reward=reward), patch.dict(EXPLORATION_ITEM_REWARDS, {("camp", "useful_clue"): reward}):
                with self.assertLogs("game_service", level="ERROR"):
                    response = self.post_action(explore_camp(), "invalid", start["csrf_token"])
                self.assertEqual(response.status_code, 500)
                self.assertEqual(response.json["error"]["code"], "INTERNAL_ERROR")
        self.assertEqual(self.get_state(), start)

    @patch.dict(EXPLORATION_ITEM_REWARDS, CLUE_REWARDS, clear=True)
    def test_exploration_item_log_failure_rolls_back_and_allows_retry(self):
        start = self.get_state()
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.9
        with patch.object(game_service, "_write_action_log", side_effect=RuntimeError("log failed")):
            with self.assertRaisesRegex(RuntimeError, "log failed"):
                self.post_action(explore_camp(), "retry", start["csrf_token"])
        self.assertEqual(self.get_state(), start)
        with closing(main.connect_db()) as connection:
            for table in ("inventory_grant_events", "inventory_stacks", "game_logs", "game_action_requests"):
                self.assertEqual(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        retry = self.post_action(explore_camp(), "retry", start["csrf_token"])
        self.assertEqual(retry.json["result"]["item_reward"]["quantity_after"], 2)

    @patch.dict(INVENTORY_RULES, clear=True)
    def test_exploration_item_exact_large_quantities_and_stack_overflow(self):
        maximum = 2**63 - 1
        rewards = {("camp", "useful_clue"): {"item_id": "field-notes", "quantity": maximum}}
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.9
        token = self.get_state()["csrf_token"]
        with patch.dict(EXPLORATION_ITEM_REWARDS, rewards):
            first = self.post_action(explore_camp(), "first", token).json["result"]["item_reward"]
            self.assertEqual(first["quantity_granted_text"], str(maximum))
            self.assertEqual(first["quantity_after_text"], str(maximum))
            before = self.get_state()
            overflow = self.post_action(explore_camp(2), "overflow", token)
        self.assertEqual(overflow.status_code, 422)
        self.assertEqual(self.get_state(), before)

    def assert_one_concurrent_action(self, body):
        barrier = threading.Barrier(2)
        with closing(main.connect_db()) as connection:
            owner = connection.execute("SELECT owner_id FROM characters WHERE id = ?", (self.character_id,)).fetchone()[0]

        def settle(key):
            with closing(main.connect_db()) as connection:
                barrier.wait(timeout=5)
                try:
                    game_service.execute_action(
                        connection, self.character_id, owner, body, key, random_source=lambda: 0.9,
                    )
                except game_service.GameActionError as error:
                    return error.code
                return "ok"

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(settle, ("a", "b")), ["ok", "STATE_VERSION_CONFLICT"])

    @patch.dict(EXPLORATION_ITEM_REWARDS, CLUE_REWARDS, clear=True)
    def test_exploration_item_concurrent_actions_at_same_version_grant_once(self):
        initial = self.get_state()
        self.assert_one_concurrent_action(explore_camp(initial["state"]["version"]))
        current = self.get_state()
        self.assertEqual(current["state"]["inventory"][0]["quantity"], 2)
        self.assertEqual(current["state"]["character"]["experience_points"], 15)
        self.assertEqual(len(current["logs"]), 1)

    def test_exploration_settles_server_result_hp_injuries_experience_and_log(self):
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.6
        state = self.get_state()
        maximum = state["state"]["hp"]["maximum"]
        response = self.post_action(
            {
                "action": "exploration.start",
                "expected_state_version": state["state"]["version"],
                "payload": {"location_id": "camp"},
            },
            "exploration-hazard-1",
            state["csrf_token"],
        )
        self.assertEqual(response.status_code, 200, response.json)
        result = response.json["result"]
        self.assertEqual(result["result_id"], "minor_hazard")
        self.assertEqual(result["experience_awarded"], 20)
        self.assertEqual(result["hp_before"], maximum)
        self.assertEqual(result["hp_after"], maximum - 2)
        self.assertEqual(result["damage_taken"], 2)
        self.assertEqual(result["hp_lost"], 2)
        self.assertEqual(result["injuries_after"], 1)
        self.assertEqual(response.json["state_version"], 2)

        current = self.get_state()
        self.assertEqual(current["state"]["character"]["experience_points"], 20)
        self.assertEqual(current["state"]["hp"]["current"], maximum - 2)
        self.assertEqual(current["state"]["injuries"], 1)
        self.assertEqual(len(current["logs"]), 1)
        self.assertEqual(current["logs"][0]["detail"]["result_id"], "minor_hazard")

    def test_exploration_rejects_client_authored_settlement_fields(self):
        state = self.get_state()
        response = self.post_action(
            {
                "action": "exploration.start",
                "expected_state_version": state["state"]["version"],
                "payload": {"location_id": "camp", "experience": 999, "damage": 0},
            },
            "exploration-forged-1",
            state["csrf_token"],
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json["error"]["code"], "VALIDATION_FAILED")
        self.assertEqual(self.get_state()["state"]["version"], 1)

    def test_exploration_idempotency_replays_random_result_without_second_reward(self):
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.6
        state = self.get_state()
        body = {
            "action": "exploration.start",
            "expected_state_version": state["state"]["version"],
            "payload": {"location_id": "camp"},
        }
        first = self.post_action(body, "exploration-replay-1", state["csrf_token"])
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.9
        replay = self.post_action(body, "exploration-replay-1", state["csrf_token"])
        self.assertEqual(first.status_code, 200, first.json)
        self.assertEqual(replay.status_code, 200, replay.json)
        self.assertEqual(replay.json, first.json)

        current = self.get_state()
        self.assertEqual(current["state"]["character"]["experience_points"], 20)
        self.assertEqual(current["state"]["version"], 2)
        self.assertEqual(len(current["logs"]), 1)

    def test_exploration_rolls_back_when_experience_award_fails(self):
        self.get_state()
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.6
        with closing(main.connect_db()) as connection:
            owner_id = connection.execute(
                "SELECT owner_id FROM characters WHERE id = ?", (self.character_id,)
            ).fetchone()[0]

            def broken_award(db_connection, character_id, amount, *, manage_transaction=True):
                db_connection.execute(
                    "UPDATE characters SET experience_points = 999 WHERE id = ?",
                    (character_id,),
                )
                raise RuntimeError("forced award failure")

            with patch.object(game_service, "award_experience", side_effect=broken_award):
                with self.assertRaises(RuntimeError):
                    game_service.execute_action(
                        connection,
                        self.character_id,
                        owner_id,
                        {
                            "action": "exploration.start",
                            "expected_state_version": 1,
                            "payload": {"location_id": "camp"},
                        },
                        "exploration-rollback-1",
                        random_source=lambda: 0.6,
                    )

            self.assertEqual(
                connection.execute(
                    "SELECT experience_points FROM characters WHERE id = ?", (self.character_id,)
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT state_version FROM game_states WHERE character_id = ?", (self.character_id,)
                ).fetchone()[0],
                1,
            )
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM game_logs").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM game_action_requests").fetchone()[0], 0)

    def test_exploration_applies_hp_maximum_gain_before_damage_on_level_up(self):
        main.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.6
        initial = self.get_state()
        old_maximum = initial["state"]["hp"]["maximum"]
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "UPDATE characters SET experience_points = 290 WHERE id = ?",
                (self.character_id,),
            )
            connection.execute(
                "UPDATE game_states SET hp_current = ? WHERE character_id = ?",
                (old_maximum - 3, self.character_id),
            )

        state = self.get_state()
        response = self.post_action(
            {
                "action": "exploration.start",
                "expected_state_version": state["state"]["version"],
                "payload": {"location_id": "camp"},
            },
            "exploration-level-up-1",
            state["csrf_token"],
        )
        self.assertEqual(response.status_code, 200, response.json)
        result = response.json["result"]
        self.assertEqual(result["experience_awarded"], 20)
        self.assertEqual(result["hp_maximum_before"], old_maximum)
        self.assertEqual(result["hp_maximum_after"], 20)
        self.assertEqual(result["hp_after"], old_maximum - 3 + 8 - 2)
        self.assertEqual(result["damage_taken"], 2)
        self.assertEqual(result["hp_gained_from_level"], 8)
        self.assertEqual(result["hp_lost"], 0)
        self.assertEqual(self.get_state()["state"]["character"]["level"], 2)


if __name__ == "__main__":
    unittest.main()
