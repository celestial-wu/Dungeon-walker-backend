"""Tests for numbered database migrations."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

import main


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
        self.assertEqual(versions, ["001", "002", "003", "004", "005", "006", "007"])
        self.assertTrue(
            {
                "users",
                "characters",
                "game_states",
                "inventory_stacks",
                "inventory_grant_events",
                "character_wallets",
                "currency_ledger",
            }.issubset(tables)
        )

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


if __name__ == "__main__":
    unittest.main()
