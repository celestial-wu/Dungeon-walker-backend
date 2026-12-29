"""Transactional wallet and currency-ledger operations."""

from __future__ import annotations

import sqlite3
import uuid

try:
    from .db import utc_now
    from .game_catalog import EXCHANGE_RATES
    from .game_errors import GameActionError, validate_intent
except ImportError:
    from db import utc_now
    from game_catalog import EXCHANGE_RATES
    from game_errors import GameActionError, validate_intent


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
    # An explicit split survives credits and small debits. If a debit needs
    # change, recalculate denominations from the new balance on the next read.
    if delta_copper < 0:
        connection.execute("""
            DELETE FROM wallet_denominations WHERE character_id = ?
            AND gold * gold_copper + silver * silver_copper > ?
        """, (character_id, next_balance))
    connection.execute(
        """
        INSERT INTO currency_ledger
        (id, character_id, action_event_id, delta_copper, balance_after, reason_code, created_at, sequence)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (str(uuid.uuid4()), character_id, action_event_id, delta_copper, next_balance, reason_code, now, sequence),
    )
    return next_balance


def exchange_rates() -> dict:
    if (isinstance(EXCHANGE_RATES, dict) and set(EXCHANGE_RATES) == {"gold", "silver"}
            and all(type(n) is int for n in EXCHANGE_RATES.values())
            and 1 < EXCHANGE_RATES["silver"] < EXCHANGE_RATES["gold"] <= 2**53 - 1
            and EXCHANGE_RATES["gold"] % EXCHANGE_RATES["silver"] == 0):
        return {**EXCHANGE_RATES, "copper": 1}
    return {}


def exchange_version(rates: dict) -> str:
    # Both denominations are public. Copper is always the base unit.
    return f"{rates['gold']}:{rates['silver']}"


def coin_counts(connection, character_id: str, total: int, *, rates=None) -> dict:
    if rates is None:
        rates = exchange_rates()
    if not rates:
        return {}
    row = connection.execute("""
        SELECT gold, silver FROM wallet_denominations
        WHERE character_id = ? AND gold_copper = ? AND silver_copper = ?
    """, (character_id, rates["gold"], rates["silver"])).fetchone()
    if row:
        gold, silver = row["gold"], row["silver"]
        copper = total - gold * rates["gold"] - silver * rates["silver"]
        if copper < 0:
            raise GameActionError("INTERNAL_ERROR", "钱包面额数据异常", 500)
    else:
        gold, remainder = divmod(total, rates["gold"])
        silver, copper = divmod(remainder, rates["silver"])
    return {"gold": gold, "silver": silver, "copper": copper}


def exchange_currency(connection, character_id: str, payload: dict) -> dict:
    fields = ("from_unit", "to_unit")
    if "exchange_version" in payload:
        fields += ("exchange_version",)
    validate_intent(payload, *fields, quantity=True)
    rates = exchange_rates()
    if not rates:
        raise GameActionError("ACTION_NOT_ALLOWED", "暂未开放货币兑换", 409)
    if "exchange_version" in payload and payload["exchange_version"] != exchange_version(rates):
        raise GameActionError("EXCHANGE_RATES_CHANGED", "汇率已变化，本次未兑换，请重新确认。", 409)
    source, target, quantity = payload["from_unit"], payload["to_unit"], payload["quantity"]
    if source not in rates or target not in rates or source == target:
        raise GameActionError("VALIDATION_FAILED", "请选择两种不同的有效币种", 422)
    amount, remainder = divmod(quantity * rates[source], rates[target])
    if remainder:
        raise GameActionError("VALIDATION_FAILED", "兑换金额不能整除目标面额", 422)
    total = ensure_wallet(connection, character_id)
    coins = coin_counts(connection, character_id, total, rates=rates)
    if coins[source] < quantity:
        raise GameActionError("INSUFFICIENT_FUNDS", "来源币种数量不足", 422)
    coins[source] -= quantity
    coins[target] += amount
    connection.execute("""
        INSERT INTO wallet_denominations (character_id, gold, silver, gold_copper, silver_copper)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(character_id) DO UPDATE SET gold = excluded.gold, silver = excluded.silver,
            gold_copper = excluded.gold_copper, silver_copper = excluded.silver_copper
    """, (character_id, coins["gold"], coins["silver"], rates["gold"], rates["silver"]))
    names = {"gold": "金币", "silver": "银币", "copper": "铜币"}
    return {
        "from_unit": source, "to_unit": target, "quantity": quantity, "received": amount,
        "balance_after": total, "message": f"你将 {quantity} 枚{names[source]}兑换为 {amount} 枚{names[target]}。",
    }
