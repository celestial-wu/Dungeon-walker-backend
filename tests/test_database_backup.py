"""Tests for validated SQLite backup and restore operations."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import main
from migrations import MIGRATION_MODULES
from database_backup import DatabaseIntegrityError, create_backup, restore_backup
from tests.test_game_actions import valid_payload


class DatabaseBackupTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.old_database = main.app.config["DATABASE"]
        self.root = Path(self.directory.name)
        self.database_path = self.root / "source.sqlite3"
        main.app.config.update(TESTING=True, DATABASE=str(self.database_path))
        main.init_db()
        client = main.app.test_client()
        client.post("/api/v1/auth/register", json={"username": "backup_user", "password": "test-pass"})
        response = client.post("/api/v1/characters", json=valid_payload())
        self.character_id = response.json["character"]["id"]

    def tearDown(self):
        main.app.config["DATABASE"] = self.old_database
        self.directory.cleanup()

    def test_backup_restore_round_trip_preserves_data_and_passes_audit(self):
        backup_path = self.root / "backup.sqlite3"
        restored_path = self.root / "restored.sqlite3"

        backup_result = create_backup(self.database_path, backup_path)
        restore_result = restore_backup(backup_path, restored_path)

        self.assertTrue(backup_result["audit"]["ok"])
        self.assertTrue(restore_result["audit"]["ok"])
        with closing(sqlite3.connect(restored_path)) as connection:
            self.assertEqual(
                connection.execute("SELECT name FROM characters WHERE id = ?", (self.character_id,)).fetchone()[0],
                "河岸行者",
            )
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0],
                             len(MIGRATION_MODULES))

    def test_cli_creates_and_restores_a_backup(self):
        project_root = Path(__file__).resolve().parents[1]
        backup_path = self.root / "cli-backup.sqlite3"
        restored_path = self.root / "cli-restored.sqlite3"

        create_process = subprocess.run(
            [sys.executable, str(project_root / "database_backup.py"), "create", "--source", str(self.database_path), "--output", str(backup_path)],
            cwd=project_root,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(create_process.returncode, 0, create_process.stdout + create_process.stderr)
        self.assertTrue(json.loads(create_process.stdout)["audit"]["ok"])

        restore_process = subprocess.run(
            [sys.executable, str(project_root / "database_backup.py"), "restore", str(backup_path), "--target", str(restored_path)],
            cwd=project_root,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(restore_process.returncode, 0, restore_process.stdout + restore_process.stderr)
        self.assertTrue(json.loads(restore_process.stdout)["audit"]["ok"])
        self.assertTrue(restored_path.is_file())

    def test_existing_destination_is_not_overwritten(self):
        destination = self.root / "existing.sqlite3"
        destination.write_bytes(b"keep-existing-content")

        with self.assertRaises(FileExistsError):
            create_backup(self.database_path, destination)

        self.assertEqual(destination.read_bytes(), b"keep-existing-content")

    def test_invalid_database_is_not_published_as_backup(self):
        with sqlite3.connect(self.database_path) as connection:
            connection.execute(
                "UPDATE characters SET choices_json = '{invalid' WHERE id = ?",
                (self.character_id,),
            )
        destination = self.root / "invalid-backup.sqlite3"

        with self.assertRaises(DatabaseIntegrityError) as raised:
            create_backup(self.database_path, destination)

        self.assertIn("完整性检查", str(raised.exception))
        self.assertFalse(destination.exists())


if __name__ == "__main__":
    unittest.main()
