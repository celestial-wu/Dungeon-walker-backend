"""Tests for transactional wallet and currency-ledger operations."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

import main
from currency_service import CurrencyError, apply_currency_delta, ensure_wallet


def valid_payload():
    return {
        "name": "账本测试者",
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


class CurrencyServiceTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.old_database = main.app.config["DATABASE"]
        self.path = Path(self.directory.name) / "currency.sqlite3"
        main.app.config.update(TESTING=True, DATABASE=str(self.path))
        main.init_db()
        self.client = main.app.test_client()
        registration = self.client.post(
            "/api/v1/auth/register", json={"username": "wallet_user", "password": "test-pass"}
        )
        self.assertEqual(registration.status_code, 201, registration.json)
        response = self.client.post("/api/v1/characters", json=valid_payload())
        self.assertEqual(response.status_code, 201, response.json)
        self.character_id = response.json["character"]["id"]

    def tearDown(self):
        main.app.config["DATABASE"] = self.old_database
        self.directory.cleanup()

    def test_state_exposes_zero_copper_wallet_and_initializes_it_once(self):
        for _ in range(2):
            response = self.client.get(f"/api/v1/game/{self.character_id}/state")
            self.assertEqual(response.status_code, 200, response.json)
            self.assertEqual(response.json["state"]["currency"], {"copper_total": 0})
        with sqlite3.connect(self.path) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM character_wallets WHERE character_id = ?", (self.character_id,)
                ).fetchone()[0],
                1,
            )
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM currency_ledger").fetchone()[0], 0)

    def test_delta_updates_wallet_and_replay_does_not_apply_twice(self):
        with main.connect_db() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self.assertEqual(ensure_wallet(connection, self.character_id), 0)
            first_balance = apply_currency_delta(
                connection, self.character_id, 75, "quest_reward", "quest-event-1"
            )
            self.assertEqual(first_balance, 75)
            connection.commit()

            connection.execute("BEGIN IMMEDIATE")
            self.assertEqual(
                apply_currency_delta(connection, self.character_id, 75, "quest_reward", "quest-event-1"),
                75,
            )
            second_balance = apply_currency_delta(
                connection, self.character_id, -20, "shop_purchase", "shop-event-1"
            )
            connection.commit()

        self.assertEqual(second_balance, 55)
        with sqlite3.connect(self.path) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT copper_total FROM character_wallets WHERE character_id = ?", (self.character_id,)
                ).fetchone()[0],
                55,
            )
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM currency_ledger").fetchone()[0], 2)

    def test_event_conflict_and_insufficient_funds_leave_balance_unchanged(self):
        with main.connect_db() as connection:
            connection.execute("BEGIN IMMEDIATE")
            apply_currency_delta(connection, self.character_id, 10, "quest_reward", "event-shared")
            connection.commit()

            connection.execute("BEGIN IMMEDIATE")
            with self.assertRaises(CurrencyError) as conflict:
                apply_currency_delta(connection, self.character_id, 11, "quest_reward", "event-shared")
            self.assertEqual(conflict.exception.code, "CURRENCY_EVENT_CONFLICT")
            connection.rollback()

            connection.execute("BEGIN IMMEDIATE")
            with self.assertRaises(CurrencyError) as insufficient:
                apply_currency_delta(connection, self.character_id, -11, "shop_purchase", "event-overdraw")
            self.assertEqual(insufficient.exception.code, "INSUFFICIENT_FUNDS")
            connection.rollback()

        with sqlite3.connect(self.path) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT copper_total FROM character_wallets WHERE character_id = ?", (self.character_id,)
                ).fetchone()[0],
                10,
            )
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM currency_ledger").fetchone()[0], 1)

    def test_delta_requires_valid_nonzero_integer_and_active_transaction(self):
        with main.connect_db() as connection:
            with self.assertRaises(RuntimeError):
                ensure_wallet(connection, self.character_id)
            connection.execute("BEGIN IMMEDIATE")
            for invalid in (0, True, 1.5):
                with self.subTest(invalid=invalid):
                    with self.assertRaises(CurrencyError) as error:
                        apply_currency_delta(connection, self.character_id, invalid, "test", "invalid-event")
                    self.assertEqual(error.exception.code, "VALIDATION_FAILED")
            connection.rollback()


if __name__ == "__main__":
    unittest.main()
