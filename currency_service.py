"""Transactional wallet and currency-ledger operations."""

from __future__ import annotations

import sqlite3
import uuid

try:
    from .db import utc_now
except ImportError:
    from db import utc_now


MAX_SQLITE_INTEGER = 2**63 - 1


class CurrencyError(Exception):
    """A validated currency operation that cannot be settled."""

    def __init__(self, code: str, message: str, status: int):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _require_write_transaction(connection: sqlite3.Connection) -> None:
    if not connection.in_transaction:
        raise RuntimeError("currency operations require an active write transaction")


def ensure_wallet(connection: sqlite3.Connection, character_id: str) -> int:
    """Create an empty wallet if needed and return its copper balance.

    Callers must hold a transaction so wallet creation is atomic with the
    surrounding state read or action.
    """
    _require_write_transaction(connection)
    connection.execute(
        """
        INSERT INTO character_wallets (character_id, copper_total, updated_at)
        VALUES (?, 0, ?)
        ON CONFLICT(character_id) DO NOTHING
        """,
        (character_id, utc_now()),
    )
    row = connection.execute(
        "SELECT copper_total FROM character_wallets WHERE character_id = ?",
        (character_id,),
    ).fetchone()
    if row is None:
        raise RuntimeError("wallet initialization did not create a wallet")
    return int(row["copper_total"])


def apply_currency_delta(
    connection: sqlite3.Connection,
    character_id: str,
    delta_copper: int,
    reason_code: str,
    action_event_id: str,
) -> int:
    """Apply one trusted server-side credit or debit and record its event.

    The caller owns the transaction boundary and must use a write transaction
    such as ``BEGIN IMMEDIATE``. Replaying an identical event is a no-op and
    returns the balance recorded when that event was first applied.
    """
    _require_write_transaction(connection)
    if (
        isinstance(delta_copper, bool)
        or not isinstance(delta_copper, int)
        or delta_copper == 0
        or abs(delta_copper) > MAX_SQLITE_INTEGER
    ):
        raise CurrencyError("VALIDATION_FAILED", "货币变化量必须是非零整数", 422)
    if not isinstance(reason_code, str) or not 1 <= len(reason_code) <= 64:
        raise CurrencyError("VALIDATION_FAILED", "reason_code 长度必须为 1 到 64", 422)
    if not isinstance(action_event_id, str) or not 1 <= len(action_event_id) <= 128:
        raise CurrencyError("VALIDATION_FAILED", "action_event_id 长度必须为 1 到 128", 422)
    if not isinstance(character_id, str) or not character_id:
        raise CurrencyError("VALIDATION_FAILED", "角色 ID 无效", 422)
    character_exists = connection.execute(
        "SELECT 1 FROM characters WHERE id = ?", (character_id,)
    ).fetchone()
    if character_exists is None:
        raise CurrencyError("CHARACTER_NOT_FOUND", "角色不存在", 404)

    existing = connection.execute(
        """
        SELECT character_id, delta_copper, reason_code, balance_after
        FROM currency_ledger WHERE action_event_id = ?
        """,
        (action_event_id,),
    ).fetchone()
    if existing:
        if (
            existing["character_id"] != character_id
            or existing["delta_copper"] != delta_copper
            or existing["reason_code"] != reason_code
        ):
            raise CurrencyError("CURRENCY_EVENT_CONFLICT", "货币事件 ID 已用于其他结算", 409)
        return int(existing["balance_after"])

    wallet = connection.execute(
        "SELECT copper_total FROM character_wallets WHERE character_id = ?",
        (character_id,),
    ).fetchone()
    current_balance = int(wallet["copper_total"]) if wallet is not None else 0
    next_balance = current_balance + delta_copper
    if next_balance < 0:
        raise CurrencyError("INSUFFICIENT_FUNDS", "钱币不足", 422)
    if next_balance > MAX_SQLITE_INTEGER:
        raise CurrencyError("VALIDATION_FAILED", "钱包余额超出可保存范围", 422)

    now = utc_now()
    if wallet is None:
        ensure_wallet(connection, character_id)
    sequence = connection.execute(
        "SELECT COALESCE(MAX(sequence), 0) + 1 FROM currency_ledger"
    ).fetchone()[0]
    connection.execute(
        """
        UPDATE character_wallets
        SET copper_total = ?, updated_at = ?
        WHERE character_id = ?
        """,
        (next_balance, now, character_id),
    )
    connection.execute(
        """
        INSERT INTO currency_ledger
        (id, character_id, action_event_id, delta_copper, balance_after, reason_code, created_at, sequence)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (str(uuid.uuid4()), character_id, action_event_id, delta_copper, next_balance, reason_code, now, sequence),
    )
    return next_balance
