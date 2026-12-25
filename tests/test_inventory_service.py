"""Tests for trusted transactional inventory grants."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import main
from inventory_service import InventoryError, grant_inventory_item


def valid_payload():
    return {
        "name": "物品服务测试者",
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


class InventoryServiceTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.previous_database = main.app.config["DATABASE"]
        self.database_path = Path(self.directory.name) / "inventory-service.sqlite3"
        main.app.config.update(TESTING=True, DATABASE=str(self.database_path))
        main.init_db()
        client = main.app.test_client()
        registration = client.post(
            "/api/v1/auth/register",
            json={"username": "inventory_user", "password": "test-pass"},
        )
        self.assertEqual(registration.status_code, 201, registration.json)
        response = client.post("/api/v1/characters", json=valid_payload())
        self.assertEqual(response.status_code, 201, response.json)
        self.character_id = response.json["character"]["id"]

    def tearDown(self):
        main.app.config["DATABASE"] = self.previous_database
        self.directory.cleanup()

    def test_grant_creates_stack_and_identical_replay_changes_nothing(self):
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            first = grant_inventory_item(
                connection,
                self.character_id,
                "field_ration",
                3,
                "quest-reward-001",
                {"source": "quest", "grade": 1},
            )
            replay = grant_inventory_item(
                connection,
                self.character_id,
                "field_ration",
                3,
                "quest-reward-001",
                {"grade": 1, "source": "quest"},
            )
            connection.commit()

        self.assertEqual(first, replay)
        with sqlite3.connect(self.database_path) as connection:
            rows = connection.execute(
                "SELECT quantity, slot_index, metadata_json FROM inventory_stacks WHERE character_id = ?",
                (self.character_id,),
            ).fetchall()
            event_count = connection.execute(
                "SELECT COUNT(*) FROM inventory_grant_events"
            ).fetchone()[0]
        self.assertEqual(rows, [(3, 0, '{"grade":1,"source":"quest"}')])
        self.assertEqual(event_count, 1)

    def test_grants_merge_matching_stack_and_separate_different_metadata(self):
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            first = grant_inventory_item(
                connection, self.character_id, "herb", 2, "herb-grant-1", {"quality": "plain"}
            )
            merged = grant_inventory_item(
                connection, self.character_id, "herb", 4, "herb-grant-2", {"quality": "plain"}
            )
            separate = grant_inventory_item(
                connection, self.character_id, "herb", 1, "herb-grant-3", {"quality": "rare"}
            )
            connection.commit()

        self.assertEqual(first["stack_id"], merged["stack_id"])
        self.assertEqual(merged["quantity_after"], 6)
        self.assertNotEqual(merged["stack_id"], separate["stack_id"])
        with sqlite3.connect(self.database_path) as connection:
            rows = connection.execute(
                "SELECT item_id, quantity, slot_index, metadata_json FROM inventory_stacks "
                "WHERE character_id = ? ORDER BY slot_index",
                (self.character_id,),
            ).fetchall()
        self.assertEqual(rows, [
            ("herb", 6, 0, '{"quality":"plain"}'),
            ("herb", 1, 1, '{"quality":"rare"}'),
        ])

    def test_reused_event_with_different_grant_is_rejected_without_mutation(self):
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            grant_inventory_item(connection, self.character_id, "herb", 2, "shared-event")
            connection.commit()

            connection.execute("BEGIN IMMEDIATE")
            with self.assertRaises(InventoryError) as error:
                grant_inventory_item(connection, self.character_id, "herb", 3, "shared-event")
            self.assertEqual(error.exception.code, "INVENTORY_EVENT_CONFLICT")
            connection.rollback()

        with sqlite3.connect(self.database_path) as connection:
            quantity = connection.execute(
                "SELECT quantity FROM inventory_stacks WHERE character_id = ? AND item_id = 'herb'",
                (self.character_id,),
            ).fetchone()[0]
        self.assertEqual(quantity, 2)

    def test_validation_and_write_transaction_requirements(self):
        with closing(main.connect_db()) as connection:
            with self.assertRaises(RuntimeError):
                grant_inventory_item(connection, self.character_id, "herb", 1, "event")

            connection.execute("BEGIN IMMEDIATE")
            invalid_grants = (
                ("", 1, "event-1", {}),
                ("herb", 0, "event-2", {}),
                ("herb", True, "event-3", {}),
                ("herb", 1, "", {}),
                ("herb", 1, "event-4", ["not", "object"]),
                ("herb", 1, "event-5", {"unsupported": object()}),
            )
            for item_id, quantity, event_id, metadata in invalid_grants:
                with self.subTest(item_id=item_id, quantity=quantity, event_id=event_id):
                    with self.assertRaises(InventoryError) as error:
                        grant_inventory_item(
                            connection,
                            self.character_id,
                            item_id,
                            quantity,
                            event_id,
                            metadata,
                        )
                    self.assertEqual(error.exception.code, "VALIDATION_FAILED")
            connection.rollback()

    def test_missing_character_is_rejected(self):
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            with self.assertRaises(InventoryError) as error:
                grant_inventory_item(connection, "missing-character", "herb", 1, "missing-event")
            self.assertEqual(error.exception.code, "CHARACTER_NOT_FOUND")
            connection.rollback()


if __name__ == "__main__":
    unittest.main()
