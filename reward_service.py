"""Mandatory loot delivery. A failed optional purchase must never use this fallback."""

import json
import uuid

try:
    from .db import utc_now
    from .game_catalog import ITEM_CATALOG
    from .game_errors import GameActionError, validate_intent
    from .inventory_service import InventoryError, grant_inventory_item
    from .mail_service import deliver_mail
except ImportError:
    from db import utc_now
    from game_catalog import ITEM_CATALOG
    from game_errors import GameActionError, validate_intent
    from inventory_service import InventoryError, grant_inventory_item
    from mail_service import deliver_mail


def deliver_loot(connection, character_id, event_id, item_id, quantity, *, line_no=0, solo=False):
    """Keep the original receipt after a claim. Each source line can pay exactly once."""
    if not connection.in_transaction:
        raise RuntimeError("reward delivery requires an active action transaction")
    key = (character_id, event_id, line_no)
    existing = connection.execute("""
        SELECT item_id, quantity, receipt_json FROM reward_deliveries
        WHERE character_id = ? AND source_event_id = ? AND line_no = ?
    """, key).fetchone()
    if existing:
        if (item_id, quantity) != (existing["item_id"], existing["quantity"]):
            raise GameActionError("REWARD_CONFLICT", "该奖励行已用于其他物品或数量", 409)
        return json.loads(existing["receipt_json"])
    if (item_id not in ITEM_CATALOG or type(quantity) is not int or not 1 <= quantity <= 2**63 - 1
            or type(line_no) is not int or line_no < 0):
        raise GameActionError("INTERNAL_ERROR", "战利品配置异常", 500)
    name = ITEM_CATALOG[item_id]["name"]
    delivery_id = "loot-" + str(uuid.uuid4())
    now = utc_now()
    mail_id = None
    try:
        # Original single-player grants used the log event as their inventory business key.
        grant_id = event_id if solo and not line_no else delivery_id
        grant = grant_inventory_item(connection, character_id, item_id, quantity, grant_id)
        destination = "inventory"
        receipt = {**grant, "name": name}
    except InventoryError as error:
        if error.code != "CAPACITY_EXCEEDED":
            raise
        try:
            mail_id = deliver_mail(connection, character_id, delivery_id, {
                "title": "暂存的战利品 · " + name, "body": "结算时背包已满或超重。腾出空间后即可领取。",
                "items": {item_id: quantity},
            })
            destination = "mail"
        except GameActionError as failure:
            if failure.code != "MAILBOX_FULL":
                raise
            destination = "pending"
        receipt = {"item_id": item_id, "name": name, "quantity_granted": quantity,
                   "delivery_id": delivery_id, "destination": destination, "mail_id": mail_id}
    for field in ("quantity_granted", "quantity_after"):
        if receipt.get(field, 0) > 2**53 - 1:
            receipt[field + "_text"] = str(receipt[field])
    immediate = destination == "inventory"
    connection.execute("""
        INSERT INTO reward_deliveries
        (character_id, source_event_id, line_no, delivery_id, item_id, name, quantity, destination,
         mail_id, created_at, claimed_at, claim_event_id, receipt_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (*key, delivery_id, item_id, name, quantity, destination, mail_id, now,
          now if immediate else None, event_id if immediate else None, json.dumps(receipt, ensure_ascii=False)))
    return receipt


def loot_text(item):
    label = f"{item['name']} × {item['quantity_granted']}"
    if item.get("destination") == "mail":
        return f"背包装不下，{label} 已寄到邮箱。"
    if item.get("destination") == "pending":
        return f"背包和邮箱已满，{label} 已保留在邮箱的「待领战利品」。"
    return f"获得{label}。"


def outstanding(connection, character_id):
    rows = connection.execute("""
        SELECT destination, COUNT(*) AS count FROM reward_deliveries
        WHERE character_id = ? AND claimed_at IS NULL GROUP BY destination
    """, (character_id,))
    return {row["destination"]: row["count"] for row in rows}


def pending_loot(connection, character_id, before, limit):
    anchor = 0
    if before is not None:
        row = connection.execute("""
            SELECT id FROM reward_deliveries WHERE delivery_id = ? AND character_id = ? AND destination = 'pending'
        """, (before, character_id)).fetchone()
        if not row:
            raise GameActionError("VALIDATION_FAILED", "待领战利品游标无效", 422)
        anchor = row["id"]
    rows = connection.execute("""
        SELECT delivery_id, name, item_id, quantity, created_at FROM reward_deliveries
        WHERE character_id = ? AND destination = 'pending' AND claimed_at IS NULL AND id > ?
        ORDER BY id LIMIT ?
    """, (character_id, anchor, limit + 1)).fetchall()
    items = [dict(row, quantity_text=str(row["quantity"])) for row in rows[:limit]]
    return {"rewards": items, "next_cursor": items[-1]["delivery_id"] if len(rows) > limit else None}


def claim_loot(connection, character_id, payload, event_id):
    validate_intent(payload, "delivery_id")
    row = connection.execute("""
        SELECT * FROM reward_deliveries WHERE character_id = ? AND delivery_id = ? AND destination = 'pending'
    """, (character_id, payload["delivery_id"])).fetchone()
    if row is None:
        raise GameActionError("CONTENT_NOT_FOUND", "未找到待领战利品，请检查邮件附件", 404)
    if row["claimed_at"] is not None:
        raise GameActionError("ACTION_NOT_ALLOWED", "这份战利品已领取", 409)
    grant_inventory_item(connection, character_id, row["item_id"], row["quantity"], row["delivery_id"])
    now = utc_now()
    connection.execute("UPDATE reward_deliveries SET claimed_at = ?, claim_event_id = ? WHERE id = ?",
                       (now, event_id, row["id"]))
    connection.execute("""
        UPDATE game_states SET state_version = state_version + 1, updated_at = ? WHERE character_id = ?
    """, (now, character_id))
    return {"delivery_id": row["delivery_id"], "message": f"已取回{row['name']} × {row['quantity']}。"}
