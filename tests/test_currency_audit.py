"""Tests for read-only currency reconciliation."""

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
from currency_audit import audit_currency_balances
from currency_service import apply_currency_delta


def valid_payload():
    return {
        "name": "审计测试者",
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


class CurrencyAuditTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.old_database = main.app.config["DATABASE"]
        self.path = Path(self.directory.name) / "currency-audit.sqlite3"
        main.app.config.update(TESTING=True, DATABASE=str(self.path))
        main.init_db()
        client = main.app.test_client()
        client.post(
            "/api/v1/auth/register",
            json={"username": "audit_user", "password": "test-pass"},
        )
        response = client.post("/api/v1/characters", json=valid_payload())
        self.assertEqual(response.status_code, 201, response.json)
        self.character_id = response.json["character"]["id"]
        client.get(f"/api/v1/game/{self.character_id}/state")

    def tearDown(self):
        main.app.config["DATABASE"] = self.old_database
        self.directory.cleanup()

    def test_clean_wallet_and_ledger_reconcile_without_writes(self):
        with closing(main.connect_db()) as connection:
            before = connection.execute(
                "SELECT copper_total FROM character_wallets WHERE character_id = ?",
                (self.character_id,),
            ).fetchone()[0]
            result = audit_currency_balances(connection)
            after = connection.execute(
                "SELECT copper_total FROM character_wallets WHERE character_id = ?",
                (self.character_id,),
            ).fetchone()[0]

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["checked_wallets"], 1)
        self.assertEqual(result["checked_ledger_entries"], 0)
        self.assertEqual(result["issues"], [])
        self.assertEqual(before, after)

    def test_audit_opens_and_closes_its_own_read_snapshot(self):
        with closing(main.connect_db()) as connection:
            self.assertFalse(connection.in_transaction)
            result = audit_currency_balances(connection)
            self.assertFalse(connection.in_transaction)

        self.assertTrue(result["ok"], result)

    def test_complete_ledger_history_reconciles_after_multiple_changes(self):
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            apply_currency_delta(connection, self.character_id, 80, "test_credit", "audit-credit-1")
            apply_currency_delta(connection, self.character_id, -25, "test_debit", "audit-debit-1")
            connection.commit()
            result = audit_currency_balances(connection)

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["checked_ledger_entries"], 2)

    def test_audit_reports_historical_and_current_balance_corruption(self):
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            apply_currency_delta(connection, self.character_id, 80, "test_credit", "audit-corrupt-1")
            connection.commit()
            connection.execute(
                "UPDATE currency_ledger SET balance_after = 79 WHERE action_event_id = ?",
                ("audit-corrupt-1",),
            )
            connection.execute(
                "UPDATE character_wallets SET copper_total = 75 WHERE character_id = ?",
                (self.character_id,),
            )
            connection.commit()
            result = audit_currency_balances(connection)

        self.assertFalse(result["ok"])
        self.assertEqual(
            {issue["code"] for issue in result["issues"]},
            {"LEDGER_BALANCE_MISMATCH", "WALLET_BALANCE_MISMATCH"},
        )

    def test_audit_reports_ledger_rows_without_wallet(self):
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            apply_currency_delta(connection, self.character_id, 5, "test_credit", "audit-orphan-1")
            connection.execute(
                "DELETE FROM character_wallets WHERE character_id = ?",
                (self.character_id,),
            )
            result = audit_currency_balances(connection)

        self.assertFalse(result["ok"])
        self.assertEqual(result["issues"][0]["code"], "LEDGER_WITHOUT_WALLET")

    def test_cli_uses_configured_database_and_returns_failure_for_findings(self):
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            apply_currency_delta(connection, self.character_id, 80, "test_credit", "audit-cli-1")
            connection.commit()
            connection.execute(
                "UPDATE character_wallets SET copper_total = 75 WHERE character_id = ?",
                (self.character_id,),
            )
            connection.commit()

        project_root = Path(__file__).resolve().parents[1]
        environment = os.environ.copy()
        environment["DUNGEON_DB_PATH"] = str(self.path)
        process = subprocess.run(
            [sys.executable, str(project_root / "currency_audit.py")],
            cwd=project_root,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(process.returncode, 1, process.stdout + process.stderr)
        report = json.loads(process.stdout)
        self.assertFalse(report["ok"])
        self.assertEqual(report["issues"][0]["character_id"], self.character_id)


if __name__ == "__main__":
    unittest.main()
