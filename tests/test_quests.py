"""Explore, complete and claim one-time quests without a server or live database."""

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
import quest_service
from database_audit import audit_database
from tests.quest_fixture import QUEST_DEFINITIONS

with tempfile.TemporaryDirectory() as import_dir, patch.dict(
    os.environ, DUNGEON_DB_PATH=str(Path(import_dir) / "import.sqlite3")
):
    import main
    from tests.test_game_actions import valid_payload


QUEST_ID = "river-survey"
CLAIM = {"quest_id": QUEST_ID}
CAMP = {"location_id": "camp"}
RIVER = {"location_id": "river"}


@patch.dict(catalog.ADVENTURE_RULES, exploration_seconds=0)
class QuestTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for context in (
            patch.dict(main.app.config, TESTING=True, DATABASE=str(Path(directory.name) / "quests.sqlite3"),
                       GAME_RANDOM_SOURCE=lambda: 0.0),
            patch.dict(catalog.QUEST_DEFINITIONS, deepcopy(QUEST_DEFINITIONS), clear=True),
        ):
            context.start()
            self.addCleanup(context.stop)
        self.rule = catalog.QUEST_DEFINITIONS[QUEST_ID]
        main.init_db()
        self.client = main.app.test_client()
        response = self.client.post("/api/v1/auth/register", json={"username": "quest_user", "password": "test-pass"})
        self.assertEqual(response.status_code, 201)
        self.character = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]
        self.cid = self.character["id"]
        self.url = "/api/v1/game/" + self.cid
        self.token = None

    def rows(self, sql, args=()):
        with closing(main.connect_db()) as connection:
            return [tuple(row) for row in connection.execute(sql, args)]

    def get(self, path):
        response = self.client.get(self.url + path)
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def quests(self):
        return self.get("/quests")["quests"]

    def offer(self, index=0):
        quest = self.quests()[index]
        return {"quest_id": quest["quest_id"], "quest_version": quest["quest_version"]}

    def act(self, action, payload, version, *, key=None, error=None):
        if not self.token:
            self.token = self.get("/state")["csrf_token"]
        response = self.client.post(
            self.url + "/actions",
            json={"action": action, "expected_state_version": version, "payload": payload},
            headers={"X-CSRF-Token": self.token, "Idempotency-Key": key or f"{action}-{version}"},
        )
        if error:
            self.assertGreaterEqual(response.status_code, 400)
            self.assertEqual(response.json["error"]["code"], error, response.json)
        else:
            self.assertEqual(response.status_code, 200, response.json)
            self.assertEqual(response.json["state_version"], version + 1)
            self.assertEqual(response.json["logs"][0]["detail"], {"action": action, **response.json["result"]})
        return response.json

    def camp_goal(self):
        self.rule["objectives"]["survey"].update(location_id="camp", required=1)

    def test_listing_is_read_only_and_owner_only(self):
        path = self.url + "/quests"
        other = main.app.test_client()
        self.assertEqual(other.get(path).status_code, 401)
        other.post("/api/v1/auth/register", json={"username": "visitor", "password": "test-pass"})
        self.assertEqual(other.get(path).status_code, 404)
        self.assertEqual(self.client.get(path + "?location_id=river").status_code, 422)
        body = {"action": "quest.accept", "payload": self.offer(), "expected_state_version": 1}
        self.assertEqual(self.client.post(self.url + "/actions", json=body).status_code, 403)
        other_id = other.post("/api/v1/characters", json=valid_payload()).json["character"]["id"]
        token = other.get(f"/api/v1/game/{other_id}/state").json["csrf_token"]
        headers = {"Idempotency-Key": "other", "X-CSRF-Token": token}
        self.assertEqual(other.post(self.url + "/actions", json=body, headers=headers).status_code, 404)
        listing = self.get("/quests")
        self.assertEqual(listing["state_version"], 1)
        entry, = listing["quests"]
        self.assertEqual(entry["status"], "available")
        self.assertEqual(entry["reward_copper"], 15)
        self.assertEqual(entry["objectives"], [{"objective_id": "survey", "location_id": "river",
                         "location_name": "寇托斯河谷", "progress": 0, "required": 2}])
        for table in ("game_states", "character_wallets", "quest_instances", "game_logs"):
            self.assertFalse(self.rows(f"SELECT 1 FROM {table} WHERE character_id=?", (self.cid,)))
        with patch.dict(catalog.QUEST_DEFINITIONS, clear=True):
            self.assertEqual(self.quests(), [])

    def test_target_exploration_and_one_time_claim(self):
        offer = self.offer()
        self.act("quest.claim", CLAIM, 1, error="ACTION_NOT_ALLOWED")
        accepted = self.act("quest.accept", offer, 1)
        self.assertEqual(self.act("quest.accept", offer, 1), accepted)
        self.act("quest.accept", offer, 2, error="ACTION_NOT_ALLOWED")
        self.act("quest.claim", CLAIM, 2, error="ACTION_NOT_ALLOWED")
        self.assertNotIn("quest_progress", self.act("exploration.start", CAMP, 2)["result"])
        self.act("travel.move", {"destination_id": "river"}, 3)
        self.assertEqual(self.quests()[0]["objectives"][0]["progress"], 0)
        first = self.act("exploration.start", RIVER, 4)
        self.assertEqual(self.act("exploration.start", RIVER, 4), first)
        self.assertEqual(first["result"]["quest_progress"][0]["progress"], 1)
        self.assertEqual(self.quests()[0]["status"], "active")
        self.act("quest.claim", CLAIM, 5, error="ACTION_NOT_ALLOWED")
        second = self.act("exploration.start", RIVER, 5)
        self.assertTrue(second["result"]["quest_progress"][0]["completed"])
        self.assertIn("可领取奖励", second["result"]["message"])
        self.assertEqual(self.quests()[0]["status"], "complete")
        self.assertNotIn("quest_progress", self.act("exploration.start", RIVER, 6)["result"])
        self.assertEqual(self.get("/state")["state"]["currency"]["copper_total"], 0)
        receipt = self.act("quest.claim", CLAIM, 7)
        self.assertEqual(self.act("quest.claim", CLAIM, 7), receipt)
        self.act("quest.claim", CLAIM, 8, error="ACTION_NOT_ALLOWED")
        self.act("quest.accept", offer, 8, error="ACTION_NOT_ALLOWED")
        self.assertEqual(self.quests()[0]["status"], "claimed")
        self.assertEqual(self.rows("SELECT progress FROM quest_objectives"), [(2,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM quest_progress_events"), [(2,)])
        event_id = receipt["logs"][0]["event_id"]
        self.assertEqual(self.rows("SELECT claim_event_id FROM quest_instances"), [(event_id,)])
        self.assertEqual(self.rows("SELECT action_event_id, delta_copper, reason_code FROM currency_ledger"),
                         [(event_id, 15, "quest.claim")])
        state = self.get("/state")
        self.assertEqual(len(state["logs"]), 7)
        self.assertEqual(state["state"]["currency"]["copper_total"], 15)
        self.assertEqual(state["state"]["time_of_day"], "night")
        with closing(main.connect_db()) as connection:
            self.assertTrue(audit_database(connection)["ok"])

    def test_action_fields_eligibility_and_version_are_server_owned(self):
        offer = self.offer()
        before = self.get("/state")
        for payload in (CLAIM, {**offer, "quest_id": []}, {**offer, "quest_version": ""},
                        {**offer, "status": "complete"}, {**offer, "reward_copper": 999}):
            self.act("quest.accept", payload, 1, error="VALIDATION_FAILED")
        self.act("quest.accept", {**offer, "quest_id": "absent"}, 1, error="CONTENT_NOT_FOUND")
        self.act("quest.claim", {**CLAIM, "reward_copper": 999}, 1, error="VALIDATION_FAILED")
        self.act("exploration.start", {**CAMP, "quest_progress": 1}, 1, error="VALIDATION_FAILED")
        self.act("quest.accept", offer, 2, error="STATE_VERSION_CONFLICT")
        for change in ({"minimum_level": 2}, {"location_id": "river"}):
            with patch.dict(self.rule, change):
                self.assertEqual(self.quests(), [])
                locked = quest_service._preview(QUEST_ID, self.rule)
                self.act("quest.accept", {**CLAIM, "quest_version": locked["quest_version"]},
                         1, error="ACTION_NOT_ALLOWED")
        self.assertEqual(self.get("/state"), before)
        self.assertFalse(self.rows("SELECT * FROM quest_instances"))

    def test_stale_offer_rejected_and_accepted_terms_survive_removal(self):
        self.camp_goal()
        offer = self.offer()
        for change in ({"reward_copper": 30}, {"version": "v2"}, {"title": "新版"},
                       {"objectives": {"new": {"location_id": "river", "required": 3}}}):
            with patch.dict(self.rule, change):
                self.act("quest.accept", offer, 1, error="QUEST_CHANGED")
        self.act("quest.accept", offer, 1)
        self.rule.update(version="v2", title="新任务", reward_copper=99, objectives={"x": {**RIVER, "required": 3}})
        entry, = self.quests()
        self.assertEqual((entry["title"], entry["definition_version"], entry["reward_copper"]), ("河谷勘察", "v1", 15))
        with patch.dict(catalog.QUEST_DEFINITIONS, clear=True):
            self.act("exploration.start", CAMP, 2)
            self.assertEqual(self.quests()[0]["status"], "complete")
            receipt = self.act("quest.claim", CLAIM, 3)
            self.assertEqual(receipt["result"]["balance_after"], 15)
        self.assertEqual([q["status"] for q in self.quests()], ["claimed"])

    def test_progress_event_deduplicates_per_goal_and_checks_all_locations(self):
        self.rule["objectives"]["camp"] = {**CAMP, "required": 2}
        catalog.QUEST_DEFINITIONS["other"] = {**self.rule, "objectives": {"near": {**CAMP, "required": 1}}}
        self.act("exploration.start", CAMP, 1)
        self.act("quest.accept", self.offer(), 2)
        self.act("quest.accept", self.offer(1), 3)
        first = self.act("exploration.start", CAMP, 4)
        self.assertEqual(len(first["result"]["quest_progress"]), 2)
        with closing(main.connect_db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            self.assertEqual(quest_service.record_exploration(conn, self.cid, "camp", first["logs"][0]["event_id"]), [])
        self.assertEqual(self.rows("SELECT progress FROM quest_objectives WHERE objective_id='camp'"), [(1,)])
        self.act("exploration.start", CAMP, 5)
        self.assertEqual([q["status"] for q in self.quests()], ["active", "complete"])
        self.act("travel.move", {"destination_id": "river"}, 6)
        self.act("exploration.start", RIVER, 7)
        self.act("exploration.start", RIVER, 8)
        self.assertEqual([q["status"] for q in self.quests()], ["complete", "complete"])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM quest_progress_events"), [(5,)])

    def test_invalid_rules_are_not_offered_or_accepted(self):
        offer = self.offer()
        for change in ({"reward_copper": True}, {"reward_copper": 2**63}, {"version": ""},
                       {"objectives": {}}, {"objectives": {"x": {**CAMP, "required": 0}}},
                       {"objectives": {"x": {"location_id": "missing", "required": 1}}},
                       {"objectives": {"x": {**CAMP, "required": 1, "progress": 1}}}, {"expire": 1}):
            with self.subTest(change=change), patch.dict(self.rule, change):
                with self.assertLogs("quest_service", level="ERROR"):
                    self.assertEqual(self.quests(), [])
                self.act("quest.accept", offer, 1, error="INTERNAL_ERROR")
        self.assertFalse(self.rows("SELECT * FROM quest_instances"))

    def test_late_failure_rolls_back_each_transition_and_allows_retry(self):
        self.camp_goal()
        for version, (action, payload) in enumerate((
            ("quest.accept", self.offer()), ("exploration.start", CAMP), ("quest.claim", CLAIM),
        ), start=1):
            before = self.get("/state"), self.get("/quests")
            with patch.object(game_service, "_write_action_log", side_effect=RuntimeError("rollback")):
                with self.assertRaisesRegex(RuntimeError, "rollback"):
                    self.act(action, payload, version)
            self.assertEqual((self.get("/state"), self.get("/quests")), before)
            self.assertEqual(self.rows("SELECT COUNT(*) FROM game_action_requests"), [(version - 1,)])
            self.assertEqual(self.rows("SELECT COUNT(*) FROM quest_progress_events"), [(int(version == 3),)])
            self.assertFalse(self.rows("SELECT * FROM currency_ledger"))
            self.act(action, payload, version)
        self.assertEqual(self.get("/state")["state"]["currency"]["copper_total"], 15)

    def test_overflow_keeps_reward_unclaimed(self):
        self.camp_goal()
        with patch.dict(catalog.INITIAL_ASSETS, copper=2**63 - 1):
            self.act("quest.accept", self.offer(), 1)
        self.act("exploration.start", CAMP, 2)
        before = self.get("/state")
        self.act("quest.claim", CLAIM, 3, error="VALIDATION_FAILED")
        self.assertEqual(self.get("/state"), before)
        self.assertEqual(self.rows("SELECT status, claim_event_id, claimed_at FROM quest_instances"),
                         [("complete", None, None)])

    def test_concurrent_claims_pay_large_reward_once(self):
        self.camp_goal()
        reward = 2**53 + 1
        self.rule["reward_copper"] = reward
        self.assertEqual(self.quests()[0]["reward_copper_text"], str(reward))
        self.act("quest.accept", self.offer(), 1)
        self.act("exploration.start", CAMP, 2)
        body = {"action": "quest.claim", "expected_state_version": 3, "payload": CLAIM}
        barrier = threading.Barrier(2)

        def attempt(key):
            with closing(main.connect_db()) as conn:
                barrier.wait(timeout=5)
                try:
                    receipt = game_service.execute_action(conn, self.cid, self.character["owner_id"], body, key)
                    return receipt["result"]["balance_after_text"]
                except game_service.GameActionError as error:
                    return error.code

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(list(pool.map(attempt, ("one", "two"))), [str(reward), "STATE_VERSION_CONFLICT"])
        self.assertEqual(self.rows("SELECT delta_copper FROM currency_ledger"), [(reward,)])
        self.assertEqual(self.get("/state")["state"]["currency"]["copper_total_text"], str(reward))
        self.assertEqual(self.get("/quests")["state_version"], 4)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM game_logs"), [(3,)])

    def test_second_character_cannot_advance_or_claim_first_characters_quest(self):
        self.camp_goal()
        self.act("quest.accept", self.offer(), 1)
        other = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]
        first_url = self.url
        self.url = "/api/v1/game/" + other["id"]
        self.assertEqual(self.quests()[0]["status"], "available")
        self.act("quest.accept", self.offer(), 1)
        self.act("exploration.start", CAMP, 2)
        self.assertEqual(self.quests()[0]["status"], "complete")
        self.url = first_url
        self.assertEqual(self.quests()[0]["status"], "active")
        self.act("quest.claim", CLAIM, 2, error="ACTION_NOT_ALLOWED")
        self.assertFalse(self.rows("SELECT * FROM currency_ledger"))
