"""Read-only currency wallet and ledger reconciliation."""

from __future__ import annotations

import json
import sqlite3
import sys


def audit_currency_balances(connection: sqlite3.Connection) -> dict:
    """Compare every wallet with its complete ordered ledger history.

    Currency wallets currently start at zero, so the sum of ledger deltas is
    the expected balance. When the caller has no transaction, the audit uses
    one read transaction so concurrent writes cannot produce a mixed snapshot.
    """
    owns_snapshot = not connection.in_transaction
    if owns_snapshot:
        connection.execute("BEGIN")

    try:
        result = _audit_currency_balances_in_snapshot(connection)
        if owns_snapshot:
            connection.commit()
        return result
    except Exception:
        if owns_snapshot:
            connection.rollback()
        raise


def _audit_currency_balances_in_snapshot(connection: sqlite3.Connection) -> dict:
    wallet_rows = connection.execute(
        "SELECT character_id, copper_total FROM character_wallets ORDER BY character_id"
    ).fetchall()
    issues = []
    wallet_ids = set()

    for wallet in wallet_rows:
        character_id = wallet["character_id"]
        wallet_ids.add(character_id)
        expected_balance = 0
        ledger_rows = connection.execute(
            """
            SELECT sequence, delta_copper, balance_after
            FROM currency_ledger
            WHERE character_id = ?
            ORDER BY sequence, id
            """,
            (character_id,),
        ).fetchall()

        for row in ledger_rows:
            expected_balance += row["delta_copper"]
            if expected_balance < 0:
                issues.append({
                    "code": "LEDGER_NEGATIVE_BALANCE",
                    "character_id": character_id,
                    "sequence": row["sequence"],
                    "expected_balance": expected_balance,
                })
            if row["balance_after"] != expected_balance:
                issues.append({
                    "code": "LEDGER_BALANCE_MISMATCH",
                    "character_id": character_id,
                    "sequence": row["sequence"],
                    "expected_balance": expected_balance,
                    "recorded_balance": row["balance_after"],
                })

        if wallet["copper_total"] != expected_balance:
            issues.append({
                "code": "WALLET_BALANCE_MISMATCH",
                "character_id": character_id,
                "expected_balance": expected_balance,
                "recorded_balance": wallet["copper_total"],
            })

    orphan_rows = connection.execute(
        """
        SELECT DISTINCT ledger.character_id
        FROM currency_ledger AS ledger
        LEFT JOIN character_wallets AS wallet ON wallet.character_id = ledger.character_id
        WHERE wallet.character_id IS NULL
        ORDER BY ledger.character_id
        """
    ).fetchall()
    for row in orphan_rows:
        issues.append({
            "code": "LEDGER_WITHOUT_WALLET",
            "character_id": row["character_id"],
        })

    return {
        "ok": not issues,
        "checked_wallets": len(wallet_rows),
        "checked_ledger_entries": connection.execute(
            "SELECT COUNT(*) FROM currency_ledger"
        ).fetchone()[0],
        "issues": issues,
    }


def main() -> int:
    try:
        from .app_factory import create_app
        from .db import connect_db
    except ImportError:
        from app_factory import create_app
        from db import connect_db

    app = create_app()
    connection = connect_db(app)
    try:
        result = audit_currency_balances(connection)
    finally:
        connection.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
