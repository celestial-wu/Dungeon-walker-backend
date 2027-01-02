"""Mail delivery, read receipts and atomic attachment claims against a temporary database."""

import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import game_catalog as catalog
import game_service
from database_audit import audit_database
from mail_service import deliver_mail
from tests.mail_fixture import INITIAL_MAIL

with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, DUNGEON_DB_PATH=str(Path(tmp) / "import.db")):
    import main
    from tests.test_game_actions import valid_payload


class MailTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for context in (
            patch.dict(main.app.config, TESTING=True, DATABASE=str(Path(directory.name) / "mail.db")),
            patch.dict(catalog.INITIAL_MAIL, deepcopy(INITIAL_MAIL), clear=True),
        ):
            context.start()
            self.addCleanup(context.stop)
        main.init_db()
        self.client = main.app.test_client()
        registered = self.client.post("/api/v1/auth/register", json={"username": "mail_user", "password": "test-pass"})
        self.assertEqual(registered.status_code, 201)
        self.character = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]
        self.cid = self.character["id"]
        self.url = "/api/v1/game/" + self.cid

    def rows(self, sql):
        with closing(main.connect_db()) as conn:
            return [tuple(row) for row in conn.execute(sql)]

    def get(self, path="/mail"):
        response = self.client.get(self.url + path)
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def initialize(self):
        self.token = self.get("/state")["csrf_token"]
        return [entry["mail_id"] for entry in self.get()["messages"]]

    def act(self, action, mail_id, version, *, error=None, key=None, **fields):
        response = self.client.post(self.url + "/actions", json={
            "action": action, "expected_state_version": version, "payload": {"mail_id": mail_id, **fields},
        }, headers={"X-CSRF-Token": self.token, "Idempotency-Key": key or f"{action}-{version}"})
        if error:
            self.assertGreaterEqual(response.status_code, 400)
            self.assertEqual(response.json["error"]["code"], error, response.json)
        else:
            self.assertEqual(response.status_code, 200, response.json)
            self.assertEqual(response.json["state_version"], version + 1)
            self.assertEqual(response.json["logs"][0]["detail"], {"action": action, **response.json["result"]})
        return response.json

    def test_private_inbox_read_only_and_scoped_to_recipient(self):
        path = self.url + "/mail"
        other = main.app.test_client()
        self.assertEqual(other.get(path).status_code, 401)
        other.post("/api/v1/auth/register", json={"username": "another", "password": "test-pass"})
        self.assertEqual(other.get(path).status_code, 404)
        self.assertEqual(self.get(), {"state_version": 1, "messages": [], "unread_count": 0, "next_cursor": None})
        for table in ("mail_messages", "mail_items", "game_states", "character_wallets"):
            self.assertFalse(self.rows(f"SELECT * FROM {table}"))
        gift, note = self.initialize()
        body = {"action": "mail.claim", "expected_state_version": 1, "payload": {"mail_id": gift}}
        self.assertEqual(self.client.post(self.url + "/actions", json=body).status_code, 403)
        other_id = other.post("/api/v1/characters", json=valid_payload()).json["character"]["id"]
        token = other.get(f"/api/v1/game/{other_id}/state").json["csrf_token"]
        headers = {"X-CSRF-Token": token, "Idempotency-Key": "foreign"}
        self.assertEqual(other.post(self.url + "/actions", json=body, headers=headers).status_code, 404)
        other_mail = other.get(f"/api/v1/game/{other_id}/mail").json["messages"][0]["mail_id"]
        self.assertEqual(self.client.get(path + "?before=" + other_mail).status_code, 422)
        for action in ("mail.read", "mail.claim"):
            self.act(action, other_mail, 1, error="CONTENT_NOT_FOUND")
        self.assertEqual(self.get()["unread_count"], 2)
        self.assertFalse(self.rows("SELECT * FROM currency_ledger"))

    def test_read_does_not_claim_and_details_persist(self):
        gift, note = self.initialize()
        self.assertEqual(self.initialize(), [gift, note])
        first = self.act("mail.read", gift, 1)
        self.assertEqual(self.act("mail.read", gift, 1), first)
        self.act("mail.read", gift, 2, error="ACTION_NOT_ALLOWED")
        self.act("mail.claim", note, 2, error="ACTION_NOT_ALLOWED")
        self.assertEqual(self.get()["unread_count"], 1)
        self.assertEqual(self.get()["messages"][0]["read_at"], first["result"]["read_at"])
        self.assertIsNone(self.get()["messages"][0]["claimed_at"])
        self.assertFalse(self.rows("SELECT * FROM inventory_stacks"))
        self.assertFalse(self.rows("SELECT * FROM currency_ledger"))
        self.act("mail.read", note, 2)
        self.assertEqual(self.get()["unread_count"], 0)
        self.assertEqual(len(self.get("/state")["logs"]), 2)

    def test_mixed_claim_once_uses_original_attachments_and_merges_stacks(self):
        with patch.dict(catalog.INITIAL_ASSETS, copper=3, items={"trail-ration": 1}):
            gift, _ = self.initialize()
        catalog.INITIAL_MAIL.clear()
        with patch.dict(catalog.ITEM_CATALOG["trail-ration"], name="新版名称"):
            self.assertEqual(self.get()["messages"][0]["items"][1]["name"], "旅途口粮")
            receipt = self.act("mail.claim", gift, 1)
        self.assertEqual(self.act("mail.claim", gift, 1), receipt)
        self.act("mail.claim", gift, 2, error="ACTION_NOT_ALLOWED")
        self.assertEqual(receipt["result"]["balance_after"], 15)
        self.assertEqual(self.get()["unread_count"], 1)
        self.assertEqual(self.get()["messages"][0]["claimed_at"], receipt["result"]["claimed_at"])
        self.assertEqual(self.rows("SELECT item_id, quantity FROM inventory_stacks ORDER BY item_id"),
                         [("silver-scrap", 1), ("trail-ration", 3)])
        event = receipt["logs"][0]["event_id"]
        self.assertEqual(self.rows("SELECT claim_event_id FROM mail_messages WHERE claimed_at IS NOT NULL"), [(event,)])
        self.assertEqual(self.rows("SELECT action_event_id, delta_copper FROM currency_ledger WHERE reason_code='mail.claim'"),
                         [(event, 12)])
        self.assertEqual(self.rows("SELECT action_event_id FROM inventory_grant_events WHERE action_event_id NOT LIKE 'initial:%' ORDER BY 1"),
                         [(event + ":0",), (event + ":1",)])
        state = self.get("/state")
        self.assertEqual((len(state["logs"]), state["state"]["time_of_day"]), (1, "day"))
        with closing(main.connect_db()) as conn:
            self.assertTrue(audit_database(conn)["ok"])

    def test_capacity_or_weight_failure_keeps_all_attachments_claimable(self):
        gift, _ = self.initialize()
        self.act("mail.read", gift, 1)
        before = self.get(), self.get("/state")
        for limits in ({"max_stacks": 1}, {"max_weight": 2}):
            with self.subTest(limits=limits), patch.dict(catalog.INVENTORY_RULES, limits), patch.dict(
                catalog.ITEM_WEIGHTS, {"trail-ration": 1, "silver-scrap": 1}
            ):
                self.act("mail.claim", gift, 2, error="CAPACITY_EXCEEDED")
                self.assertEqual((self.get(), self.get("/state")), before)
                for table in ("inventory_stacks", "inventory_grant_events", "currency_ledger"):
                    self.assertFalse(self.rows(f"SELECT * FROM {table}"))
        self.act("mail.claim", gift, 2)
        self.assertEqual(self.get()["messages"][0]["read_at"], before[0]["messages"][0]["read_at"])
        self.assertEqual(self.rows("SELECT copper_total FROM character_wallets"), [(12,)])

    def test_log_failure_and_wallet_overflow_roll_back_claim(self):
        gift, _ = self.initialize()
        before = self.get(), self.get("/state")
        for action in ("mail.read", "mail.claim"):
            with patch.object(game_service, "_write_action_log", side_effect=RuntimeError("rollback")):
                with self.assertRaisesRegex(RuntimeError, "rollback"):
                    self.act(action, gift, 1)
            self.assertEqual((self.get(), self.get("/state")), before)
            self.assertFalse(self.rows("SELECT * FROM game_action_requests"))
            self.assertFalse(self.rows("SELECT * FROM inventory_grant_events"))
            self.assertFalse(self.rows("SELECT * FROM currency_ledger"))
        with closing(main.connect_db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            huge = deliver_mail(conn, self.cid, "huge", {"title": "金币", "body": "测试", "copper": 2**63 - 1})
        self.act("mail.claim", huge, 1)
        before = self.get(), self.get("/state")
        self.act("mail.claim", gift, 2, error="VALIDATION_FAILED")
        self.assertEqual((self.get(), self.get("/state")), before)

    def test_delivery_retries_and_invalid_initial_mail_roll_back(self):
        with patch.dict(catalog.INITIAL_MAIL, broken={"title": "无效", "body": "测试", "items": {"unknown": 1}}):
            error = self.client.get(self.url + "/state")
            self.assertEqual(error.status_code, 500)
            for table in ("game_states", "mail_messages", "mail_items", "character_wallets"):
                self.assertFalse(self.rows(f"SELECT * FROM {table}"))
        gift, _ = self.initialize()
        original = INITIAL_MAIL["camp-supplies"]
        with closing(main.connect_db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            self.assertEqual(deliver_mail(conn, self.cid, "camp-supplies", original), gift)
            with self.assertRaises(game_service.GameActionError) as conflict:
                deliver_mail(conn, self.cid, "camp-supplies", {**original, "copper": 2})
            self.assertEqual(conflict.exception.code, "MAIL_DELIVERY_CONFLICT")
            for change in ({"copper": True}, {"copper": -1}, {"copper": 2**63}, {"items": {"old-coin": 0}},
                           {"items": {"old-coin": True}}, {"body": ""}, {"title": " "}, {"read_at": "now"}):
                with self.assertRaises(game_service.GameActionError):
                    deliver_mail(conn, self.cid, "invalid", {**original, **change})
        self.assertEqual(self.get()["unread_count"], 2)

    def test_pagination_is_stable_across_new_deliveries_and_rejects_invalid_cursors(self):
        gift, note = self.initialize()
        first = self.get("/mail?limit=1")
        self.assertEqual(first["next_cursor"], gift)
        self.assertEqual(first["unread_count"], 2)
        with closing(main.connect_db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            newer = deliver_mail(conn, self.cid, "new", INITIAL_MAIL["camp-news"])
        second = self.get("/mail?limit=1&before=" + gift)
        self.assertEqual([m["mail_id"] for m in second["messages"]], [note])
        self.assertIsNone(second["next_cursor"])
        self.assertEqual(second["unread_count"], 3)
        self.assertEqual([m["mail_id"] for m in self.get()["messages"]], [newer, gift, note])
        for query in ("limit=0", "limit=101", "limit=1&limit=1", "before=", "before=-1", "before=999",
                      "before=9223372036854775808", "before=1&before=2", "character_id=other"):
            self.assertEqual(self.client.get(self.url + "/mail?" + query).status_code, 422)
        with closing(main.connect_db()) as conn, conn:
            conn.execute("UPDATE mail_messages SET deleted_at='removed' WHERE id=?", (gift,))
        self.assertEqual(self.get()["unread_count"], 2)
        self.act("mail.read", gift, 1, error="CONTENT_NOT_FOUND")
        self.act("mail.claim", gift, 1, error="CONTENT_NOT_FOUND")

    def test_client_can_only_select_mail_and_cannot_reuse_a_key(self):
        gift, note = self.initialize()
        for action in ("mail.read", "mail.claim"):
            for value in (None, [], 1, "", "-1", "01", str(2**63)):
                self.act(action, value, 1, error="VALIDATION_FAILED")
            for fields in ({"body": "new"}, {"copper": 99}, {"items": {}}, {"read_at": "now"}, {"claimed": True}):
                self.act(action, gift, 1, error="VALIDATION_FAILED", **fields)
        self.act("mail.send", gift, 1, error="ACTION_NOT_ALLOWED")
        self.act("mail.read", note, 1, key="used")
        self.act("mail.claim", gift, 1, key="used", error="IDEMPOTENCY_KEY_REUSED")
        self.act("mail.claim", gift, 1, error="STATE_VERSION_CONFLICT")
        self.assertFalse(self.rows("SELECT * FROM currency_ledger"))
        self.assertEqual(self.get()["unread_count"], 1)

    @patch.dict(catalog.INVENTORY_RULES, max_weight=2**53 + 1)
    def test_single_type_attachments_keep_exact_large_integers(self):
        n = 2**53 + 1
        with patch.dict(catalog.INITIAL_MAIL, {
            "money": {"title": "钱币", "body": "测试", "copper": n},
            "goods": {"title": "物品", "body": "测试", "items": {"old-coin": n}},
        }, clear=True):
            goods, money = self.initialize()
        first, second = self.get()["messages"]
        self.assertEqual(first["items"][0]["quantity_text"], str(n))
        self.assertEqual(second["copper_text"], str(n))
        receipt = self.act("mail.claim", goods, 1)["result"]
        self.assertNotIn("balance_after", receipt)
        self.assertEqual(receipt["items"], first["items"])
        self.assertFalse(self.rows("SELECT * FROM currency_ledger"))
        receipt = self.act("mail.claim", money, 2)["result"]
        self.assertEqual((receipt["balance_after_text"], receipt["copper_text"]), (str(n), str(n)))
        self.assertEqual(self.get("/state")["state"]["inventory"][0]["quantity_text"], str(n))

    def test_concurrent_claims_only_pay_once(self):
        gift, _ = self.initialize()
        body = {"action": "mail.claim", "expected_state_version": 1, "payload": {"mail_id": gift}}
        barrier = threading.Barrier(2)

        def attempt(key):
            with closing(main.connect_db()) as connection:
                barrier.wait(timeout=5)
                try:
                    receipt = game_service.execute_action(connection, self.cid, self.character["owner_id"], body, key)
                    return receipt["result"]["balance_after"]
                except game_service.GameActionError as error:
                    return error.code

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(list(pool.map(attempt, ("one", "two"))), [12, "STATE_VERSION_CONFLICT"])
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger"), [(12,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM inventory_grant_events"), [(2,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM game_logs"), [(1,)])
        self.assertEqual(self.get()["state_version"], 2)
