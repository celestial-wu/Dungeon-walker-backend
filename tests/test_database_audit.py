"""Tests for the read-only structural database audit."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import main
from database_audit import audit_database


def valid_payload():
    return {
        "name": "数据审计测试者",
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


class DatabaseAuditTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.previous_database = main.app.config["DATABASE"]
        self.database_path = Path(self.directory.name) / "database-audit.sqlite3"
        main.app.config.update(TESTING=True, DATABASE=str(self.database_path))
        main.init_db()
        client = main.app.test_client()
        client.post(
            "/api/v1/auth/register",
            json={"username": "data_audit_user", "password": "test-pass"},
        )
        response = client.post("/api/v1/characters", json=valid_payload())
        self.assertEqual(response.status_code, 201, response.json)
        self.character_id = response.json["character"]["id"]
        client.get(f"/api/v1/game/{self.character_id}/state")

    def tearDown(self):
        main.app.config["DATABASE"] = self.previous_database
        self.directory.cleanup()

    def test_clean_database_passes_and_leaves_connection_out_of_transaction(self):
        with closing(main.connect_db()) as connection:
            self.assertFalse(connection.in_transaction)
            result = audit_database(connection)
            self.assertFalse(connection.in_transaction)

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["integrity_check"], ["ok"])
        self.assertEqual(result["missing_tables"], [])
        self.assertEqual(result["foreign_key_issues"], [])
        self.assertEqual(result["invalid_json"], [])
        self.assertTrue(result["currency"]["ok"])

    def test_invalid_json_is_reported_with_row_and_column(self):
        with closing(main.connect_db()) as connection:
            connection.execute(
                "UPDATE characters SET choices_json = ? WHERE id = ?",
                ("{invalid", self.character_id),
            )
            connection.commit()
            result = audit_database(connection)

        self.assertFalse(result["ok"])
        self.assertEqual(result["invalid_json"], [{
            "code": "INVALID_JSON",
            "table": "characters",
            "row_key": self.character_id,
            "column": "choices_json",
        }])

    def test_invalid_inventory_grant_json_is_reported(self):
        with closing(main.connect_db()) as connection:
            connection.execute(
                """
                INSERT INTO inventory_grant_events
                (action_event_id, character_id, item_id, quantity, metadata_json, result_json, created_at)
                VALUES ('audit-event', ?, 'herb', 1, '{invalid', '{}', 'test')
                """,
                (self.character_id,),
            )
            connection.commit()
            result = audit_database(connection)

        self.assertFalse(result["ok"])
        self.assertEqual(result["invalid_json"], [{
            "code": "INVALID_JSON",
            "table": "inventory_grant_events",
            "row_key": "audit-event",
            "column": "metadata_json",
        }])

    def test_foreign_key_violation_is_reported(self):
        with closing(main.connect_db()) as connection:
            connection.execute("PRAGMA foreign_keys = OFF")
            connection.execute(
                """
                INSERT INTO character_wallets (character_id, copper_total, updated_at)
                VALUES ('missing-character', 0, 'test')
                """
            )
            connection.commit()
            result = audit_database(connection)

        self.assertFalse(result["ok"])
        self.assertEqual(result["foreign_key_issues"][0]["table"], "character_wallets")
        self.assertEqual(result["foreign_key_issues"][0]["parent_table"], "characters")

    def test_missing_party_table_is_reported(self):
        with closing(main.connect_db()) as connection:
            connection.execute("DROP TABLE party_quest_progress_events")
            connection.commit()
            result = audit_database(connection)

        self.assertFalse(result["ok"])
        self.assertEqual(result["missing_tables"], ["party_quest_progress_events"])

    def test_invalid_party_action_response_json_is_reported(self):
        with closing(main.connect_db()) as connection:
            connection.execute(
                """
                INSERT INTO party_action_requests
                (character_id, idempotency_key, request_hash, response_json, created_at)
                VALUES (?, 'audit-party-event', 'hash', '{invalid', 'test')
                """,
                (self.character_id,),
            )
            connection.commit()
            result = audit_database(connection)

        self.assertFalse(result["ok"])
        self.assertEqual(result["invalid_json"], [{
            "code": "INVALID_JSON",
            "table": "party_action_requests",
            "row_key": self.character_id,
            "column": "response_json",
        }])

    def test_invalid_party_event_json_is_reported(self):
        with closing(main.connect_db()) as connection:
            connection.execute(
                """
                INSERT INTO parties
                (id, captain_character_id, status, version, created_at, updated_at, dissolved_at)
                VALUES ('audit-party', ?, 'active', 1, 'test', 'test', NULL)
                """,
                (self.character_id,),
            )
            connection.execute(
                """
                INSERT INTO party_events (party_id, event_type, detail_json, created_at)
                VALUES ('audit-party', 'test', '{invalid', 'test')
                """
            )
            connection.commit()
            result = audit_database(connection)

        self.assertFalse(result["ok"])
        self.assertEqual(result["invalid_json"], [{
            "code": "INVALID_JSON",
            "table": "party_events",
            "row_key": 1,
            "column": "detail_json",
        }])

    def test_cli_opens_database_read_only_and_reports_clean_result(self):
        project_root = Path(__file__).resolve().parents[1]
        environment = os.environ.copy()
        environment["DUNGEON_DB_PATH"] = str(self.database_path)
        process = subprocess.run(
            [sys.executable, str(project_root / "database_audit.py")],
            cwd=project_root,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertTrue(json.loads(process.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
