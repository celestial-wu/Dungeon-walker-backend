"""Transactional helpers for trusted server-side inventory grants."""

from __future__ import annotations

import json
import sqlite3
import uuid

try:
    from .currency_service import MAX_SQLITE_INTEGER
    from .db import utc_now
    from .game_catalog import BANK_RULES, INVENTORY_RULES, ITEM_CATALOG, ITEM_WEIGHTS
except ImportError:
    from currency_service import MAX_SQLITE_INTEGER
    from db import utc_now
    from game_catalog import BANK_RULES, INVENTORY_RULES, ITEM_CATALOG, ITEM_WEIGHTS


class InventoryError(Exception):
    """A validated inventory operation that cannot be settled."""

    def __init__(self, code: str, message: str, status: int):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _require_write_transaction(connection: sqlite3.Connection) -> None:
    if not connection.in_transaction:
        raise RuntimeError("inventory operations require an active write transaction")


def _canonical_metadata(metadata: dict) -> str:
    if not isinstance(metadata, dict):
        raise InventoryError("VALIDATION_FAILED", "物品 metadata 必须是 JSON 对象", 422)
    try:
        canonical = json.dumps(
            metadata,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        encoded = canonical.encode("utf-8")
        if len(encoded) > 64 * 1024:
            raise InventoryError("VALIDATION_FAILED", "物品 metadata 超出可保存范围", 422)
        return canonical
    except (TypeError, ValueError, RecursionError, UnicodeEncodeError) as error:
        raise InventoryError("VALIDATION_FAILED", "物品 metadata 必须是有效 JSON", 422) from error


def _capacity_limits(container_id):
    rules = BANK_RULES if container_id == "bank" else INVENTORY_RULES
    if not isinstance(rules, dict):
        raise InventoryError("INTERNAL_ERROR", "容器容量配置异常", 500)
    limit = rules.get("max_stacks")
    weight_limit = rules.get("max_weight")
    if any(value is not None and (type(value) is not int or value < 1)
           for value in (limit, weight_limit)):
        raise InventoryError("INTERNAL_ERROR", "容器容量配置异常", 500)
    return limit, weight_limit


def _unit_weight(item_id):
    value = ITEM_WEIGHTS.get(item_id) if isinstance(ITEM_WEIGHTS, dict) else None
    if value is None and item_id not in ITEM_CATALOG and isinstance(INVENTORY_RULES, dict):
        value = INVENTORY_RULES.get("legacy_weight")
    if type(value) is not int or value < 0:
        raise InventoryError("INTERNAL_ERROR", "物品重量配置异常", 500)
    return value


def _container_weight(connection, character_id, container_id, rows=None):
    if rows is None:
        rows = connection.execute(
            "SELECT item_id, quantity FROM inventory_stacks WHERE character_id = ? AND container_id = ?",
            (character_id, container_id),
        )
    # Python integers keep the sum exact even above SQLite's integer range.
    return sum(_unit_weight(row["item_id"]) * row["quantity"] for row in rows)


def capacity_summary(connection, character_id, container_id, *, all_rows=None):
    """Report configured limits using the complete container in the current read transaction."""
    try:
        limit, weight_limit = _capacity_limits(container_id)
    except InventoryError:
        return {"unavailable": True}
    result = {}
    if limit is not None:
        result["max_stacks"] = limit
    if weight_limit is not None:
        result["max_weight"] = weight_limit
        try:
            result["weight"] = _container_weight(connection, character_id, container_id, all_rows)
        except InventoryError:
            # Keep old items readable and removable if their weight is missing.
            result["weight"] = None
    for key, value in list(result.items()):
        if value is not None and value > 2**53 - 1:
            result[key + "_text"] = str(value)
    return result


def check_capacity(connection, character_id, container_id, item_id, quantity, *, new_stack):
    """Check incoming items before either a grant or a container transfer."""
    limit, weight_limit = _capacity_limits(container_id)
    if new_stack and limit is not None:
        count = connection.execute(
            "SELECT COUNT(*) FROM inventory_stacks WHERE character_id = ? AND container_id = ?",
            (character_id, container_id),
        ).fetchone()[0]
        if count >= limit:
            raise InventoryError("CAPACITY_EXCEEDED", "银行容量不足" if container_id == "bank" else "背包容量不足", 422)

    if weight_limit is not None:
        total = _container_weight(connection, character_id, container_id)
        if total + _unit_weight(item_id) * quantity > weight_limit:
            raise InventoryError("CAPACITY_EXCEEDED", "超出容器负重上限", 422)


def require_unreserved(connection, stack, quantity):
    if quantity == stack["quantity"] and connection.execute(
        "SELECT 1 FROM character_equipment WHERE inventory_stack_id = ?", (stack["id"],)
    ).fetchone():
        raise InventoryError("ACTION_NOT_ALLOWED", "请先卸下已装备的物品", 409)


def consume_stack(connection, character_id, stack, quantity):
    """Consume a validated backpack selection without removing equipped units."""
    require_unreserved(connection, stack, quantity)
    remaining = stack["quantity"] - quantity
    if remaining:
        connection.execute("""
            UPDATE inventory_stacks SET quantity = ?, updated_at = ?
            WHERE id = ? AND character_id = ? AND container_id = 'inventory'
        """, (remaining, utc_now(), stack["id"], character_id))
    else:
        connection.execute("""
            DELETE FROM inventory_stacks
            WHERE id = ? AND character_id = ? AND container_id = 'inventory'
        """, (stack["id"], character_id))
    return remaining


def grant_inventory_item(
    connection: sqlite3.Connection,
    character_id: str,
    item_id: str,
    quantity: int,
    action_event_id: str,
    metadata: dict | None = None,
) -> dict:
    """Grant a trusted item to a character's inventory inside its transaction.

    Identical event replays return their first result without changing stacks.
    A reused event ID with different grant contents raises an idempotency
    conflict. Callers own commit and rollback, and should acquire a write lock
    before invoking this helper.
    """
    _require_write_transaction(connection)
    if not isinstance(character_id, str) or not character_id:
        raise InventoryError("VALIDATION_FAILED", "角色 ID 无效", 422)
    if not isinstance(item_id, str) or not item_id.strip() or len(item_id) > 128:
        raise InventoryError("VALIDATION_FAILED", "物品 ID 必须是 1 到 128 字符", 422)
    if (
        isinstance(quantity, bool)
        or not isinstance(quantity, int)
        or quantity < 1
        or quantity > MAX_SQLITE_INTEGER
    ):
        raise InventoryError("VALIDATION_FAILED", "物品数量必须是有效正整数", 422)
    if not isinstance(action_event_id, str) or not action_event_id.strip() or len(action_event_id) > 128:
        raise InventoryError("VALIDATION_FAILED", "业务事件 ID 必须是 1 到 128 字符", 422)
    canonical_metadata = _canonical_metadata({} if metadata is None else metadata)

    character_exists = connection.execute(
        "SELECT 1 FROM characters WHERE id = ?", (character_id,)
    ).fetchone()
    if character_exists is None:
        raise InventoryError("CHARACTER_NOT_FOUND", "角色不存在", 404)

    existing = connection.execute(
        """
        SELECT character_id, item_id, quantity, metadata_json, result_json
        FROM inventory_grant_events
        WHERE action_event_id = ?
        """,
        (action_event_id,),
    ).fetchone()
    if existing is not None:
        if (
            existing["character_id"] != character_id
            or existing["item_id"] != item_id
            or existing["quantity"] != quantity
            or existing["metadata_json"] != canonical_metadata
        ):
            raise InventoryError("INVENTORY_EVENT_CONFLICT", "物品事件 ID 已用于其他发放", 409)
        return json.loads(existing["result_json"])

    stack = connection.execute(
        """
        SELECT id, quantity
        FROM inventory_stacks
        WHERE character_id = ? AND container_id = 'inventory'
          AND item_id = ? AND metadata_json = ?
        """,
        (character_id, item_id, canonical_metadata),
    ).fetchone()
    check_capacity(connection, character_id, "inventory", item_id, quantity, new_stack=stack is None)
    if stack is not None:
        next_quantity = stack["quantity"] + quantity
        if next_quantity > MAX_SQLITE_INTEGER:
            raise InventoryError("VALIDATION_FAILED", "物品堆叠数量超出可保存范围", 422)
        connection.execute(
            """
            UPDATE inventory_stacks
            SET quantity = ?, updated_at = ?
            WHERE id = ? AND character_id = ? AND container_id = 'inventory'
            """,
            (next_quantity, utc_now(), stack["id"], character_id),
        )
        stack_id = stack["id"]
    else:
        next_slot = connection.execute(
            """
            SELECT COALESCE(MAX(slot_index), -1) + 1
            FROM inventory_stacks
            WHERE character_id = ? AND container_id = 'inventory'
            """,
            (character_id,),
        ).fetchone()[0]
        stack_id = str(uuid.uuid4())
        now = utc_now()
        connection.execute(
            """
            INSERT INTO inventory_stacks
            (id, character_id, container_id, item_id, quantity, slot_index,
             metadata_json, created_at, updated_at)
            VALUES (?, ?, 'inventory', ?, ?, ?, ?, ?, ?)
            """,
            (
                stack_id,
                character_id,
                item_id,
                quantity,
                next_slot,
                canonical_metadata,
                now,
                now,
            ),
        )
        next_quantity = quantity

    result = {
        "stack_id": stack_id,
        "item_id": item_id,
        "quantity_granted": quantity,
        "quantity_after": next_quantity,
    }
    connection.execute(
        """
        INSERT INTO inventory_grant_events
        (action_event_id, character_id, item_id, quantity, metadata_json, result_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            action_event_id,
            character_id,
            item_id,
            quantity,
            canonical_metadata,
            json.dumps(result, ensure_ascii=False, separators=(",", ":")),
            utc_now(),
        ),
    )
    return result
