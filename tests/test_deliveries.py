"""D03. Destination uniqueness, capacity boundaries, active transaction rollback."""

from unittest.mock import patch

import game_catalog as rules
import game_service
from game_errors import GameActionError
from inventory_service import grant_inventory_item
from reward_service import deliver_loot
from tests.adventure_case import AdventureCase


class DeliveryTest(AdventureCase):
    def seed(self, item, count, event="seed"):
        with self.db() as db, db:
            db.execute("BEGIN IMMEDIATE")
            return grant_inventory_item(db, self.cid, item, count, event)["stack_id"]

    def deliveries(self):
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM reward_deliveries ORDER BY id")]

    def test_bank_full_stack_merge_weight_and_crafting_sources(self):
        self.snapshot()
        self.assertEqual(self.get("bank")["capacity"], {"max_stacks": 8, "max_weight": 120, "weight": 0})
        stack = self.seed("blue-reed", 3)
        with patch.dict(rules.BANK_RULES, max_stacks=1, max_weight=2):
            for _ in range(2):
                self.act("bank.deposit", stack_id=stack, quantity=1, replay=True)
            self.assertEqual(self.get("bank")["capacity"]["weight"], 2)
            self.act("bank.deposit", stack_id=stack, quantity=1, error="CAPACITY_EXCEEDED")
            self.assertEqual(self.stack("blue-reed", "bank")["quantity"], 2)
        ingredient = next(i for i in self.get("economy")["recipes"][0]["ingredients"] if i["item_id"] == "blue-reed")
        self.assertEqual((ingredient["available"], ingredient["bank"]), (1, 2))
        self.assertEqual(ingredient["sources"][0]["feature"], "bank")
        self.act("craft.start", recipe_id="weave-gauze", error="INSUFFICIENT_ITEMS")
        self.act("bank.withdraw", stack_id=self.stack("blue-reed", "bank")["id"], quantity=2)
        self.assertEqual(self.stack("blue-reed")["quantity"], 3)
        self.travel("river")
        self.assertEqual(self.client.get(self.url + "bank").status_code, 409)

    @patch.dict(rules.INVENTORY_RULES, max_stacks=1, max_weight=2)
    def test_exact_capacity_and_overweight_drop_is_mailed_once(self):
        self.travel("river")
        self.seed("blue-reed", 1)
        first = self.act("exploration.start", location_id="river", replay=True)
        self.assertEqual(first["item_reward"]["quantity_after"], 2)
        second = self.act("exploration.start", location_id="river", replay=True)
        reward = second["item_reward"]
        self.assertEqual(reward["destination"], "mail")
        self.assertIn("已寄到邮箱", second["message"])
        self.assertEqual(self.snapshot()["guide"]["outstanding"], {"mail": 1})
        self.assertEqual(self.get("rewards")["rewards"], [])
        self.assertEqual(len(self.deliveries()), 2)
        self.act("reward.claim", delivery_id=reward["delivery_id"], error="CONTENT_NOT_FOUND")
        self.act("mail.claim", mail_id=reward["mail_id"], error="CAPACITY_EXCEEDED")
        self.assertIsNone(self.deliveries()[1]["claimed_at"])
        self.act("inventory.drop", stack_id=self.stack("blue-reed")["id"], quantity=1)
        self.act("mail.claim", mail_id=reward["mail_id"], replay=True)
        self.assertEqual(self.stack("blue-reed")["quantity"], 2)
        self.assertTrue(self.deliveries()[1]["claimed_at"])
        self.assertEqual(self.snapshot()["guide"]["outstanding"], {})
        self.assertEqual(self.snapshot()["character"]["experience_points"], 36)
        self.act("mail.claim", mail_id=reward["mail_id"], error="ACTION_NOT_ALLOWED")

    @patch.dict(rules.INVENTORY_RULES, max_stacks=1)
    @patch.dict(rules.MAIL_RULES, max_unclaimed=1)
    def test_both_full_pending_is_paginated_and_retry_preserves_destination(self):
        self.travel("river")
        stack = self.seed("gauze", 1)
        results = [self.act("exploration.start", location_id="river", replay=True)["item_reward"]
                   for _ in range(3)]
        self.assertEqual([row["destination"] for row in results], ["mail", "pending", "pending"])
        self.assertEqual(self.snapshot()["guide"]["outstanding"], {"mail": 1, "pending": 2})
        page = self.get("rewards?limit=1")
        key = results[1]["delivery_id"]
        self.assertEqual(page["next_cursor"], key)
        self.act("reward.claim", delivery_id=key, error="CAPACITY_EXCEEDED")
        other, oid = self.new_player()
        token = other.get(f"/api/v1/game/{oid}/state").json["csrf_token"]
        forged = other.post(f"/api/v1/game/{oid}/actions", json={
            "action": "reward.claim", "expected_state_version": 1, "payload": {"delivery_id": key},
        }, headers={"X-CSRF-Token": token, "Idempotency-Key": "not-owner"})
        self.assertEqual(forged.status_code, 404)
        self.act("inventory.drop", stack_id=stack, quantity=1)
        self.act("reward.claim", delivery_id=key, replay=True)
        self.act("reward.claim", delivery_id=key, error="ACTION_NOT_ALLOWED")
        self.assertEqual(self.get("rewards?before=" + key)["rewards"][0]["delivery_id"], results[2]["delivery_id"])
        source = self.deliveries()[1]["source_event_id"]
        with self.db() as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.assertEqual(deliver_loot(db, self.cid, source, "blue-reed", 1), results[1])
            with self.assertRaises(GameActionError):
                deliver_loot(db, self.cid, source, "blue-reed", 2)
        self.assertEqual(self.stack("blue-reed")["quantity"], 1)
        self.assertEqual(len(self.deliveries()), 3)

    def test_multiple_lines_multiple_owners_and_rollback(self):
        _, other = self.new_player()
        with self.db() as db, db:
            db.execute("BEGIN IMMEDIATE")
            for owner in (other, self.cid):
                for line in (0, 1):
                    for _ in range(2):
                        deliver_loot(db, owner, "shared-round", "gauze", 1, line_no=line)
        self.assertEqual(len(self.deliveries()), 4)
        self.assertEqual(self.stack("gauze")["quantity"], 2)
        self.travel("river")
        with patch.dict(rules.INVENTORY_RULES, max_stacks=1), patch.object(
                game_service, "_write_action_log", side_effect=RuntimeError("log failed")):
            with self.assertRaisesRegex(RuntimeError, "log failed"):
                self.act("exploration.start", location_id="river")
        self.assertEqual(len(self.deliveries()), 4)
        self.assertEqual(self.get("mail")["unread_count"], 1)
        self.assertEqual(self.snapshot()["character"]["experience_points"], 0)

    def test_active_purchase_and_craft_never_overflow_into_loot(self):
        self.act("income.start", activity_id="check-lamps")
        self.seed("gauze", 2)
        self.seed("blue-reed", 3, "second")
        with patch.dict(rules.INVENTORY_RULES, max_stacks=2, max_weight=5):
            self.act("shop.buy", offer_id="buy-gauze", quantity=1, error="CAPACITY_EXCEEDED")
            self.act("craft.start", recipe_id="wrap", error="CAPACITY_EXCEEDED")
        self.assertEqual(self.get("economy")["offers"][0]["remaining"], 5)
        self.assertEqual(self.snapshot()["currency"]["copper_total"], 6)
        self.assertEqual(self.stack("blue-reed")["quantity"], 3)
        self.assertEqual(self.deliveries(), [])
