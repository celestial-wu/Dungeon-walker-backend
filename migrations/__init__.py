"""Numbered SQLite schema migrations."""

from __future__ import annotations

import importlib
import sqlite3
from datetime import datetime, timezone


MIGRATION_MODULES = (
    "migrations.001_initial_schema",
    "migrations.002_game_states",
    "migrations.003_game_action_infrastructure",
    "migrations.004_inventory_stacks",
    "migrations.005_currency_wallets",
    "migrations.006_currency_ledger_sequence",
    "migrations.007_inventory_grant_events",
    "migrations.008_equipment_and_economy",
    "migrations.009_exploration_quests",
    "migrations.010_mail",
    "migrations.011_battles",
    "migrations.012_parties",
    "migrations.013_party_quests",
    "migrations.014_reward_deliveries",
    "migrations.015_adventure_runs",
    "migrations.016_site_progress",
    "migrations.017_recovery",
    "migrations.018_battle_context",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def run_migrations(connection: sqlite3.Connection) -> None:
    """Apply each numbered migration exactly once in version order."""
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL
        )
        """
    )
    connection.commit()

    applied = {
        row["version"]
        for row in connection.execute("SELECT version FROM schema_migrations")
    }
    for module_name in MIGRATION_MODULES:
        version = module_name.rsplit(".", 1)[-1].split("_", 1)[0]
        if version in applied:
            continue
        module = importlib.import_module(module_name)
        connection.execute("BEGIN IMMEDIATE")
        try:
            module.apply(connection)
            connection.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, _utc_now()),
            )
        except Exception:
            connection.rollback()
            raise
        else:
            connection.commit()
        applied.add(version)
