"""Tests for numbered database migrations."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import main
import migrations
import game_catalog
from currency_service import apply_currency_delta
from inventory_service import grant_inventory_item
from tests.test_game_actions import valid_payload


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.old_database = main.app.config["DATABASE"]
        self.path = Path(self.directory.name) / "migrations.sqlite3"
        main.app.config.update(TESTING=True, DATABASE=str(self.path))

    def tearDown(self):
        main.app.config["DATABASE"] = self.old_database
        self.directory.cleanup()

    def test_initialization_records_numbered_migrations(self):
        main.init_db()
        with sqlite3.connect(self.path) as connection:
            versions = [
                row[0]
                for row in connection.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                )
            ]
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        self.assertEqual(versions, [f"{number:03}" for number in range(1, 19)])
        self.assertTrue(
            {
                "users",
                "characters",
                "game_states",
                "inventory_stacks",
                "inventory_grant_events",
                "character_wallets",
                "currency_ledger",
                "character_equipment",
                "shop_purchases",
                "wallet_denominations",
                "quest_instances",
                "quest_objectives",
                "quest_progress_events",
                "mail_messages",
                "mail_items",
                "battle_sessions",
                "battle_participants",
                "battle_events",
                "parties",
                "party_members",
                "party_requests",
                "party_events",
                "party_action_requests",
                "party_quest_instances",
                "party_quest_objectives",
                "party_quest_members",
                "party_quest_progress_events",
                "reward_deliveries",
                "adventure_runs",
                "adventure_rounds",
                "site_progress",
                "site_progress_events",
                "character_resources",
                "active_effects",
                "battle_context",
            }.issubset(tables)
        )

    def test_008_upgrades_existing_007_character_without_replacing_assets(self):
        with patch.object(migrations, "MIGRATION_MODULES", migrations.MIGRATION_MODULES[:7]):
            main.init_db()
        client = main.app.test_client()
        client.post("/api/v1/auth/register", json={"username": "migration", "password": "test-pass"})
        character = client.post("/api/v1/characters", json=valid_payload()).json["character"]
        cid = character["id"]
        with closing(main.connect_db()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""
                INSERT INTO game_states (character_id, hp_current, state_version, created_at, updated_at)
                VALUES (?, 3, 8, 'before', 'before')
            """, (cid,))
            grant = grant_inventory_item(connection, cid, "old-coin", 7, "old-grant")
            apply_currency_delta(connection, cid, 24, "old.credit", "old-credit")
        main.init_db()
        main.init_db()
        state = client.get(f"/api/v1/game/{cid}/state").json["state"]
        self.assertEqual((state["version"], state["hp"]["current"]), (8, 3))
        self.assertEqual(state["currency"]["copper_total"], 24)
        self.assertEqual(state["inventory"][0]["id"], grant["stack_id"])
        self.assertEqual(state["inventory"][0]["quantity"], 7)
        self.assertEqual(state["equipment"], {})
        self.assertEqual(client.get(f"/api/v1/characters/{cid}").json["character"], character)
        with closing(main.connect_db()) as connection:
            self.assertFalse(connection.execute("PRAGMA foreign_key_check").fetchall())
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    @patch.dict(game_catalog.INITIAL_MAIL, clear=True)
    @patch.dict(game_catalog.QUEST_DEFINITIONS, clear=True)
    def test_009_preserves_008_state_ledger_and_action_replay(self):
        with patch.object(migrations, "MIGRATION_MODULES", migrations.MIGRATION_MODULES[:8]):
            main.init_db()
        client = main.app.test_client()
        registered = client.post("/api/v1/auth/register", json={"username": "quest_upgrade", "password": "test-pass"})
        self.assertEqual(registered.status_code, 201, registered.json)
        cid = client.post("/api/v1/characters", json=valid_payload()).json["character"]["id"]
        url = f"/api/v1/game/{cid}"
        token = client.get(url + "/state").json["csrf_token"]
        with closing(main.connect_db()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            apply_currency_delta(connection, cid, 21, "old.credit", "old-credit")
        body = {"action": "tactic.set", "payload": {"tactic_id": "careful"}, "expected_state_version": 1}
        headers = {"X-CSRF-Token": token, "Idempotency-Key": "before-upgrade"}
        receipt = client.post(url + "/actions", json=body, headers=headers)
        self.assertEqual(receipt.status_code, 200)
        before = client.get(url + "/state").json
        main.init_db()
        main.init_db()
        self.assertEqual(client.post(url + "/actions", json=body, headers=headers).json, receipt.json)
        self.assertEqual(client.get(url + "/state").json, before)
        self.assertEqual(client.get(url + "/quests").json, {"state_version": 2, "quests": []})
        with closing(main.connect_db()) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM currency_ledger").fetchone()[0], 1)
            self.assertFalse(connection.execute("PRAGMA foreign_key_check").fetchall())

    @patch.dict(game_catalog.INITIAL_MAIL, clear=True)
    def test_010_preserves_existing_quest_without_delivering_initial_mail_again(self):
        from tests import mail_fixture, quest_fixture

        with patch.object(migrations, "MIGRATION_MODULES", migrations.MIGRATION_MODULES[:9]):
            main.init_db()
        client = main.app.test_client()
        client.post("/api/v1/auth/register", json={"username": "mail_upgrade", "password": "test-pass"})
        cid = client.post("/api/v1/characters", json=valid_payload()).json["character"]["id"]
        url = f"/api/v1/game/{cid}"
        with patch.dict(game_catalog.QUEST_DEFINITIONS, quest_fixture.QUEST_DEFINITIONS, clear=True):
            token = client.get(url + "/state").json["csrf_token"]
            quest = client.get(url + "/quests").json["quests"][0]
            receipt = client.post(url + "/actions", json={
                "action": "quest.accept", "expected_state_version": 1,
                "payload": {key: quest[key] for key in ("quest_id", "quest_version")},
            }, headers={"X-CSRF-Token": token, "Idempotency-Key": "before-mail"})
            self.assertEqual(receipt.status_code, 200, receipt.json)
        before = client.get(url + "/state").json, client.get(url + "/quests").json
        with patch.dict(game_catalog.INITIAL_MAIL, mail_fixture.INITIAL_MAIL):
            main.init_db()
            main.init_db()
            self.assertEqual((client.get(url + "/state").json, client.get(url + "/quests").json), before)
            self.assertEqual(client.get(url + "/mail").json, {
                "state_version": 2, "unread_count": 0, "messages": [], "next_cursor": None,
            })
        with closing(main.connect_db()) as connection:
            self.assertFalse(connection.execute("PRAGMA foreign_key_check").fetchall())

    def test_011_preserves_010_mail_state_and_action_replay(self):
        from tests.mail_fixture import INITIAL_MAIL

        with patch.object(migrations, "MIGRATION_MODULES", migrations.MIGRATION_MODULES[:10]):
            main.init_db()
        client = main.app.test_client()
        client.post("/api/v1/auth/register", json={"username": "battle_upgrade", "password": "test-pass"})
        cid = client.post("/api/v1/characters", json=valid_payload()).json["character"]["id"]
        url = f"/api/v1/game/{cid}"
        with patch.dict(game_catalog.INITIAL_MAIL, INITIAL_MAIL, clear=True):
            token = client.get(url + "/state").json["csrf_token"]
        mail_id = client.get(url + "/mail").json["messages"][0]["mail_id"]
        body = {"action": "mail.claim", "expected_state_version": 1, "payload": {"mail_id": mail_id}}
        headers = {"X-CSRF-Token": token, "Idempotency-Key": "before-battles"}
        receipt = client.post(url + "/actions", json=body, headers=headers)
        self.assertEqual(receipt.status_code, 200, receipt.json)
        before = client.get(url + "/state").json, client.get(url + "/mail").json
        main.init_db()
        main.init_db()
        self.assertEqual(client.post(url + "/actions", json=body, headers=headers).json, receipt.json)
        self.assertEqual((client.get(url + "/state").json, client.get(url + "/mail").json), before)
        self.assertEqual(client.get(url + "/battle").json, {"state_version": 2, "battle": None, "encounters": []})
        with closing(main.connect_db()) as connection:
            self.assertFalse(connection.execute("PRAGMA foreign_key_check").fetchall())
            self.assertIsNone(connection.execute("SELECT active_battle_id FROM game_states").fetchone()[0])

    def test_reinitialization_does_not_duplicate_migration_records(self):
        main.init_db()
        with sqlite3.connect(self.path) as connection:
            before = connection.execute(
                "SELECT version, applied_at FROM schema_migrations ORDER BY version"
            ).fetchall()

        main.init_db()
        with sqlite3.connect(self.path) as connection:
            after = connection.execute(
                "SELECT version, applied_at FROM schema_migrations ORDER BY version"
            ).fetchall()
        self.assertEqual(after, before)

    def test_012_upgrades_existing_011_database_without_changing_character_state(self):
        with patch.object(migrations, "MIGRATION_MODULES", migrations.MIGRATION_MODULES[:11]):
            main.init_db()
        client = main.app.test_client()
        client.post("/api/v1/auth/register", json={"username": "party_upgrade", "password": "test-pass"})
        character = client.post("/api/v1/characters", json=valid_payload()).json["character"]
        cid = character["id"]
        state_before = client.get(f"/api/v1/game/{cid}/state").json
        # The pre-012 database has no party tables. Reinitialize, then confirm existing state survives.
        main.init_db()
        main.init_db()
        self.assertEqual(client.get(f"/api/v1/game/{cid}/party").status_code, 200)
        self.assertEqual(client.get(f"/api/v1/game/{cid}/party").json["party"], None)
        self.assertEqual(client.get(f"/api/v1/game/{cid}/state").json, state_before)
        self.assertEqual(client.get(f"/api/v1/characters/{cid}").json["character"], character)
        with closing(main.connect_db()) as connection:
            self.assertEqual(connection.execute("SELECT version FROM schema_migrations WHERE version='012'").fetchone()[0], "012")
            self.assertFalse(connection.execute("PRAGMA foreign_key_check").fetchall())

    def test_013_upgrades_existing_party_database_without_changing_character_state(self):
        with patch.object(migrations, "MIGRATION_MODULES", migrations.MIGRATION_MODULES[:12]):
            main.init_db()
        client = main.app.test_client()
        client.post("/api/v1/auth/register", json={"username": "party_quest_upgrade", "password": "test-pass"})
        character = client.post("/api/v1/characters", json=valid_payload()).json["character"]
        cid = character["id"]
        state_before = client.get(f"/api/v1/game/{cid}/state").json
        main.init_db()
        main.init_db()
        self.assertEqual(client.get(f"/api/v1/game/{cid}/party").json["party_quests"], [])
        self.assertEqual(client.get(f"/api/v1/game/{cid}/state").json, state_before)
        with closing(main.connect_db()) as connection:
            self.assertEqual(connection.execute("SELECT version FROM schema_migrations WHERE version='013'").fetchone()[0], "013")
            self.assertFalse(connection.execute("PRAGMA foreign_key_check").fetchall())


if __name__ == "__main__":
    unittest.main()
