"""Trusted mail delivery and character-private inbox operations."""

from __future__ import annotations

import re
import sqlite3

try:
    from .currency_service import MAX_SQLITE_INTEGER, apply_currency_delta
    from .db import utc_now
    from .game_catalog import INITIAL_MAIL, ITEM_CATALOG, MAIL_RULES
    from .game_errors import GameActionError, validate_intent
    from .inventory_service import grant_inventory_item
except ImportError:
    from currency_service import MAX_SQLITE_INTEGER, apply_currency_delta
    from db import utc_now
    from game_catalog import INITIAL_MAIL, ITEM_CATALOG, MAIL_RULES
    from game_errors import GameActionError, validate_intent
    from inventory_service import grant_inventory_item


def _text(value, limit):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def _amount(key, value):
    result = {key: value}
    if value > 2**53 - 1:
        result[key + "_text"] = str(value)
    return result


def _mail_id(value):
    if not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) > MAX_SQLITE_INTEGER:
        raise GameActionError("VALIDATION_FAILED", "邮件编号无效", 422)
    return int(value)


def deliver_mail(connection: sqlite3.Connection, character_id: str, delivery_id: str, message: dict) -> str:
    """Called only by trusted server code inside its own state-changing transaction."""
    if not connection.in_transaction:
        raise RuntimeError("mail delivery requires an active transaction")
    if (not _text(delivery_id, 128) or not isinstance(message, dict)
            or message.keys() - {"title", "body", "copper", "items"}
            or not _text(message.get("title"), 128) or not _text(message.get("body"), 4000)):
        raise GameActionError("INTERNAL_ERROR", "邮件内容配置异常", 500)
    title, body = message["title"], message["body"]
    copper = message.get("copper", 0)
    items = message.get("items", {})
    if (type(copper) is not int or not 0 <= copper <= MAX_SQLITE_INTEGER or not isinstance(items, dict)
            or not all(_text(key, 128) and type(n) is int and 1 <= n <= MAX_SQLITE_INTEGER
                       for key, n in items.items())):
        raise GameActionError("INTERNAL_ERROR", "邮件附件配置异常", 500)

    existing = connection.execute("""
        SELECT id, title, body, copper FROM mail_messages WHERE character_id = ? AND delivery_id = ?
    """, (character_id, delivery_id)).fetchone()
    if existing:
        original = dict(connection.execute("SELECT item_id, quantity FROM mail_items WHERE mail_id = ?",
                                           (existing["id"],)).fetchall())
        if (existing["title"], existing["body"], existing["copper"], original) != (title, body, copper, items):
            raise GameActionError("MAIL_DELIVERY_CONFLICT", "同一投递编号不能用于不同邮件", 409)
        return str(existing["id"])

    if items or copper:
        limit = MAIL_RULES.get("max_unclaimed")
        if type(limit) is not int or limit < 0:
            raise GameActionError("INTERNAL_ERROR", "收件箱容量配置异常", 500)
        count = connection.execute("""
            SELECT COUNT(*) FROM mail_messages m
            WHERE m.character_id = ? AND m.deleted_at IS NULL AND m.claimed_at IS NULL
              AND (m.copper > 0 OR EXISTS (SELECT 1 FROM mail_items i WHERE i.mail_id = m.id))
        """, (character_id,)).fetchone()[0]
        if count >= limit:
            raise GameActionError("MAILBOX_FULL", "收件箱待领附件已满，请先领取", 409)
    # Freeze the names and quantities with the message, independently of later catalog edits.
    attachments = []
    for item_id, quantity in sorted(items.items()):
        name = ITEM_CATALOG.get(item_id, {}).get("name")
        if not _text(name, 128):
            raise GameActionError("INTERNAL_ERROR", "邮件物品配置异常", 500)
        attachments.append((item_id, name, quantity))
    mail_id = connection.execute("""
        INSERT INTO mail_messages (character_id, delivery_id, title, body, copper, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (character_id, delivery_id, title, body, copper, utc_now())).lastrowid
    connection.executemany("""
        INSERT INTO mail_items (mail_id, item_id, name, quantity) VALUES (?, ?, ?, ?)
    """, [(mail_id, *item) for item in attachments])
    return str(mail_id)


def deliver_initial_mail(connection, character_id):
    if not isinstance(INITIAL_MAIL, dict):
        raise GameActionError("INTERNAL_ERROR", "初始邮件配置异常", 500)
    for delivery_id, message in INITIAL_MAIL.items():
        deliver_mail(connection, character_id, delivery_id, message)


def _load_items(connection, ids):
    items = {key: [] for key in ids}
    if not items:
        return items
    placeholders = ",".join("?" for _ in items)
    for row in connection.execute(f"""
        SELECT mail_id, item_id, name, quantity FROM mail_items
        WHERE mail_id IN ({placeholders}) ORDER BY mail_id, item_id
    """, tuple(items)):
        items[row["mail_id"]].append({"item_id": row["item_id"], "name": row["name"],
                                      **_amount("quantity", row["quantity"])})
    return items


def inbox_page(connection, character_id, before, limit):
    params = [character_id]
    cursor = ""
    if before is not None:
        anchor = _mail_id(before)
        if not connection.execute("""
            SELECT 1 FROM mail_messages WHERE id = ? AND character_id = ? AND deleted_at IS NULL
        """, (anchor, character_id)).fetchone():
            raise GameActionError("VALIDATION_FAILED", "邮件游标无效", 422)
        cursor = "AND id < ?"
        params.append(anchor)
    rows = connection.execute(f"""
        SELECT id, title, body, copper, created_at, read_at, claimed_at FROM mail_messages
        WHERE character_id = ? AND deleted_at IS NULL {cursor} ORDER BY id DESC LIMIT ?
    """, (*params, limit + 1)).fetchall()
    page = rows[:limit]
    items = _load_items(connection, [row["id"] for row in page])
    unread = connection.execute("""
        SELECT COUNT(*) FROM mail_messages WHERE character_id = ? AND deleted_at IS NULL AND read_at IS NULL
    """, (character_id,)).fetchone()[0]
    return {
        "unread_count": unread,
        "messages": [{
            "mail_id": str(row["id"]), "title": row["title"], "body": row["body"],
            "created_at": row["created_at"], "read_at": row["read_at"], "claimed_at": row["claimed_at"],
            **_amount("copper", row["copper"]), "items": items[row["id"]],
        } for row in page],
        "next_cursor": str(page[-1]["id"]) if len(rows) > limit else None,
    }


def execute_mail(connection, character_id, action, payload, event_id):
    validate_intent(payload, "mail_id")
    mail_id = _mail_id(payload["mail_id"])
    mail = connection.execute("""
        SELECT title, copper, read_at, claimed_at FROM mail_messages
        WHERE id = ? AND character_id = ? AND deleted_at IS NULL
    """, (mail_id, character_id)).fetchone()
    if mail is None:
        raise GameActionError("CONTENT_NOT_FOUND", "邮件不存在", 404)
    now = utc_now()
    result = {"mail_id": str(mail_id), "read_at": mail["read_at"] or now}
    if action == "mail.read":
        if mail["read_at"] is not None:
            raise GameActionError("ACTION_NOT_ALLOWED", "邮件已读", 409)
        connection.execute("UPDATE mail_messages SET read_at = ? WHERE id = ? AND character_id = ?",
                           (now, mail_id, character_id))
        result["message"] = f"已阅读「{mail['title']}」。"
    elif action == "mail.claim":
        items = _load_items(connection, [mail_id])[mail_id]
        copper = mail["copper"]
        if not items and not copper:
            raise GameActionError("ACTION_NOT_ALLOWED", "这封邮件没有附件", 409)
        changed = connection.execute("""
            UPDATE mail_messages SET read_at = COALESCE(read_at, ?), claimed_at = ?, claim_event_id = ?
            WHERE id = ? AND character_id = ? AND claimed_at IS NULL AND deleted_at IS NULL
        """, (now, now, event_id, mail_id, character_id))
        if not changed.rowcount:
            raise GameActionError("ACTION_NOT_ALLOWED", "附件已领取", 409)
        labels = []
        if copper:
            balance = apply_currency_delta(connection, character_id, copper, "mail.claim", event_id)
            result.update(_amount("balance_after", balance))
            labels.append(f"{copper} 铜币")
        for index, item in enumerate(items):
            grant_inventory_item(connection, character_id, item["item_id"], item["quantity"], f"{event_id}:{index}")
            labels.append(f"{item['name']} × {item['quantity']}")
        result.update(claimed_at=now, items=items, **_amount("copper", copper))
        result["message"] = f"已领取「{mail['title']}」的附件，获得{'、'.join(labels)}。"
    else:
        raise GameActionError("ACTION_NOT_ALLOWED", "不支持该邮件动作", 409)
    connection.execute("""
        UPDATE game_states SET state_version = state_version + 1, updated_at = ? WHERE character_id = ?
    """, (now, character_id))
    return result
