"""Read-only structural and serialized-data checks for the game database."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

try:
    from .config import DEFAULT_DB_PATH
    from .currency_audit import audit_currency_balances
except ImportError:
    from config import DEFAULT_DB_PATH
    from currency_audit import audit_currency_balances


JSON_COLUMNS = (
    ("characters", "id", "base_ability_scores_json"),
    ("characters", "id", "final_ability_scores_json"),
    ("characters", "id", "choices_json"),
    ("characters", "id", "derived_stats_json"),
    ("characters", "id", "rules_snapshot_json"),
    ("characters", "id", "request_payload_json"),
    ("game_logs", "id", "detail_json"),
    ("game_action_requests", "character_id", "response_json"),
    ("battle_events", "action_event_id", "detail_json"),
    ("inventory_stacks", "id", "metadata_json"),
    ("inventory_grant_events", "action_event_id", "metadata_json"),
    ("inventory_grant_events", "action_event_id", "result_json"),
    ("party_events", "id", "detail_json"),
    ("party_action_requests", "character_id", "response_json"),
    ("reward_deliveries", "delivery_id", "receipt_json"),
    ("adventure_runs", "run_id", "snapshot_json"),
    ("adventure_runs", "run_id", "policy_json"),
    ("adventure_rounds", "run_id", "result_json"),
    ("battle_context", "battle_id", "source_json"),
    ("battle_context", "battle_id", "strategy_json"),
    ("battle_context", "battle_id", "runtime_json"),
)
REQUIRED_TABLES = {
    "schema_migrations",
    "users",
    "characters",
    "game_states",
    "game_logs",
    "game_action_requests",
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
}


def _audit_json_columns(connection: sqlite3.Connection, tables: set[str]) -> list[dict]:
    issues = []
    for table, key_column, json_column in JSON_COLUMNS:
        if table not in tables:
            continue
        rows = connection.execute(
            f'SELECT "{key_column}" AS row_key, "{json_column}" AS json_value '
            f'FROM "{table}" WHERE "{json_column}" IS NOT NULL'
        ).fetchall()
        for row in rows:
            try:
                json.loads(row["json_value"])
            except (TypeError, UnicodeDecodeError, json.JSONDecodeError):
                issues.append({
                    "code": "INVALID_JSON",
                    "table": table,
                    "row_key": row["row_key"],
                    "column": json_column,
                })
    return issues


def audit_database(connection: sqlite3.Connection) -> dict:
    """Check database integrity, foreign keys, stored JSON and currency.

    If no transaction is active, all checks run under the same read snapshot.
    The function does not change database contents.
    """
    owns_snapshot = not connection.in_transaction
    if owns_snapshot:
        connection.execute("BEGIN")

    try:
        table_names = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        missing_tables = sorted(REQUIRED_TABLES - table_names)
        integrity_results = [row[0] for row in connection.execute("PRAGMA integrity_check")]
        foreign_key_issues = [
            {
                "table": row["table"],
                "rowid": row["rowid"],
                "parent_table": row["parent"],
                "constraint_index": row["fkid"],
            }
            for row in connection.execute("PRAGMA foreign_key_check").fetchall()
        ]
        json_issues = _audit_json_columns(connection, table_names)
        currency_result = None
        if "character_wallets" in table_names and "currency_ledger" in table_names:
            currency_result = audit_currency_balances(connection)

        ok = (
            integrity_results == ["ok"]
            and not missing_tables
            and not foreign_key_issues
            and not json_issues
            and (currency_result is None or currency_result["ok"])
        )
        result = {
            "ok": ok,
            "integrity_check": integrity_results,
            "missing_tables": missing_tables,
            "foreign_key_issues": foreign_key_issues,
            "invalid_json": json_issues,
            "currency": currency_result,
        }
        if owns_snapshot:
            connection.commit()
        return result
    except Exception:
        if owns_snapshot:
            connection.rollback()
        raise


def _connect_read_only(database_path: Path) -> sqlite3.Connection:
    uri = database_path.expanduser().resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def main() -> int:
    database_path = Path(os.getenv("DUNGEON_DB_PATH", str(DEFAULT_DB_PATH)))
    try:
        connection = _connect_read_only(database_path)
    except sqlite3.Error as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False, indent=2))
        return 2

    try:
        result = audit_database(connection)
    except sqlite3.Error as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False, indent=2))
        return 2
    finally:
        connection.close()

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
