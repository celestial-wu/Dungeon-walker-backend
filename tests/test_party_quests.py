"""Shared party quest locking, progress, departure, claims and cancellation."""

from __future__ import annotations

import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import game_catalog
import game_service
import main
from inventory_service import grant_inventory_item
from party_quest_service import fail_party_quest
from game_service import GameActionError
from tests.party_quest_fixture import PARTY_QUEST_DEFINITIONS
from tests.test_game_actions import valid_payload


class PartyQuestTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.old_database = main.app.config["DATABASE"]
        self.old_random_source = main.app.config.get("GAME_RANDOM_SOURCE")
        main.app.config.update(TESTING=True, DATABASE=str(Path(directory.name) / "party-quests.sqlite3"),
                               GAME_RANDOM_SOURCE=lambda: 0.0)
        self.addCleanup(self._restore_config)
        self.catalog_patch = patch.dict(game_catalog.PARTY_QUEST_DEFINITIONS,
                                        PARTY_QUEST_DEFINITIONS, clear=True)
        timing = patch.dict(game_catalog.ADVENTURE_RULES, exploration_seconds=0)
        timing.start()
        self.addCleanup(timing.stop)
        self.catalog_patch.start()
        self.addCleanup(self.catalog_patch.stop)
        main.init_db()
        self.players = []
        self.start_count = 0
        self.captain = self.add_player("party_quest_captain")
        self.member_a = self.add_player("party_quest_member_a")
        self.member_b = self.add_player("party_quest_member_b")
        self.party_id = self.create_party()
        self.join(self.member_a)
        self.join(self.member_b)
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            grant_inventory_item(connection, self.captain["character"]["id"], "field-notes", 1,
                                 "party-quest-task-item")
            connection.commit()

    def _restore_config(self):
        main.app.config["DATABASE"] = self.old_database
        if self.old_random_source is None:
            main.app.config.pop("GAME_RANDOM_SOURCE", None)
        else:
            main.app.config["GAME_RANDOM_SOURCE"] = self.old_random_source

    def add_player(self, username):
        client = main.app.test_client()
        registered = client.post("/api/v1/auth/register", json={"username": username, "password": "test-pass"})
        self.assertEqual(registered.status_code, 201, registered.json)
        character = client.post("/api/v1/characters", json=valid_payload()).json["character"]
        player = {"client": client, "owner_id": registered.json["user"]["id"],
                  "character": character, "url": f"/api/v1/game/{character['id']}"}
        self.players.append(player)
        return player

    def rows(self, sql, args=()):
        with closing(main.connect_db()) as connection:
            return [tuple(row) for row in connection.execute(sql, args)]

    def party(self, player=None):
        player = player or self.captain
        response = player["client"].get(player["url"] + "/party")
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def party_action(self, player, action, payload, key, version=None):
        current = self.party(player)["party"]
        version = current["version"] if version is None and current else (0 if version is None else version)
        token = player["client"].get(player["url"] + "/state").json["csrf_token"]
        return player["client"].post(
            player["url"] + "/party/actions",
            json={"action": action, "expected_party_version": version, "payload": payload},
            headers={"X-CSRF-Token": token, "Idempotency-Key": key},
        )

    def create_party(self):
        response = self.party_action(self.captain, "party.create", {}, "create-party-quest-party", 0)
        self.assertEqual(response.status_code, 200, response.json)
        return response.json["result"]["party_id"]

    def join(self, player):
        party = self.party()["party"]
        invitation = self.party_action(self.captain, "party.invite",
                                       {"target_character_id": player["character"]["id"]},
                                       "invite-" + player["character"]["id"], party["version"])
        self.assertEqual(invitation.status_code, 200, invitation.json)
        request = self.party(player)["requests"][0]
        accepted = self.party_action(player, "party.request.accept", {"request_id": request["id"]},
                                     "accept-" + request["id"], request["party_version"])
        self.assertEqual(accepted.status_code, 200, accepted.json)

    def start(self, player=None):
        player = player or self.captain
        quest = next(item for item in self.party(self.captain)["available_party_quests"]
                     if item["quest_id"] == "river-survey-party")
        self.start_count += 1
        response = self.party_action(player, "party.quest.start",
                                     {"quest_id": quest["quest_id"], "quest_version": quest["quest_version"]},
                                     f"start-party-quest-{self.start_count}")
        return response

    def game_action(self, player, action, payload, key):
        state = player["client"].get(player["url"] + "/state").json
        return player["client"].post(
            player["url"] + "/actions",
            json={"action": action, "expected_state_version": state["state"]["version"],
                  "payload": payload},
            headers={"X-CSRF-Token": state["csrf_token"], "Idempotency-Key": key},
        )

    def explore_river(self, player, suffix):
        state = player["client"].get(player["url"] + "/state").json
        if state["state"]["location"]["id"] != "river":
            travel = self.game_action(player, "travel.move", {"destination_id": "river"}, "travel-" + suffix)
            self.assertEqual(travel.status_code, 200, travel.json)
        response = self.game_action(player, "exploration.start", {"location_id": "river"}, "explore-" + suffix)
        self.assertEqual(response.status_code, 200, response.json)
        return response

    def test_task_item_preview_captain_only_start_and_party_lock(self):
        self.assertEqual(self.party(self.member_a)["available_party_quests"], [])
        self.assertEqual(len(self.party()["available_party_quests"]), 1)
        member_start = self.start(self.member_a)
        self.assertEqual(member_start.status_code, 403, member_start.json)
        started = self.start()
        self.assertEqual(started.status_code, 200, started.json)
        self.assertEqual(started.json["result"]["member_count"], 3)
        invite_after_start = self.party_action(
            self.captain, "party.invite", {"target_character_id": self.add_player("party_late_joiner")["character"]["id"]},
            "invite-after-start",
        )
        self.assertEqual(invite_after_start.status_code, 409)
        self.assertEqual(invite_after_start.json["error"]["code"], "PARTY_QUEST_IN_PROGRESS")
        self.assertEqual(self.rows("SELECT quantity FROM inventory_stacks WHERE character_id=? AND item_id='field-notes'",
                                   (self.captain["character"]["id"],)), [(1,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM party_quest_members"), [(3,)])

    def test_shared_progress_departure_and_individual_idempotent_claims(self):
        started = self.start()
        self.assertEqual(started.status_code, 200, started.json)
        first = self.explore_river(self.member_a, "member-a-first")
        self.assertEqual(first.json["result"]["party_quest_progress"][0]["progress"], 1)
        self.assertEqual(self.party(self.member_b)["party_quests"][0]["objectives"][0]["progress"], 1)

        party = self.party()["party"]
        departed = self.party_action(self.captain, "party.leave", {}, "captain-leaves-during-party-quest",
                                     party["version"])
        self.assertEqual(departed.status_code, 200, departed.json)
        self.assertIsNone(self.party(self.captain)["party"])
        self.assertEqual(self.party(self.captain)["party_quests"], [])
        self.assertEqual(self.rows("SELECT left_at IS NOT NULL FROM party_quest_members WHERE character_id=?",
                                   (self.captain["character"]["id"],)), [(1,)])

        ignored = self.explore_river(self.captain, "departed-captain")
        self.assertNotIn("party_quest_progress", ignored.json["result"])
        completed = self.explore_river(self.member_b, "member-b-completes")
        self.assertTrue(completed.json["result"]["party_quest_progress"][0]["completed"])
        self.assertEqual(self.rows("SELECT status FROM party_quest_instances"), [("complete",)])

        denied = self.game_action(self.captain, "party.quest.claim", {"party_quest_id": started.json["result"]["party_quest_id"]},
                                  "departed-captain-claim")
        self.assertEqual(denied.status_code, 409, denied.json)
        for index, player in enumerate((self.member_a, self.member_b)):
            body = {"action": "party.quest.claim",
                    "expected_state_version": player["client"].get(player["url"] + "/state").json["state"]["version"],
                    "payload": {"party_quest_id": started.json["result"]["party_quest_id"]}}
            before = player["client"].get(player["url"] + "/state").json["state"]["currency"]["copper_total"]
            headers = {"X-CSRF-Token": player["client"].get(player["url"] + "/state").json["csrf_token"],
                       "Idempotency-Key": f"member-claim-{index}"}
            first_claim = player["client"].post(player["url"] + "/actions", json=body, headers=headers)
            replay = player["client"].post(player["url"] + "/actions", json=body, headers=headers)
            self.assertEqual(first_claim.status_code, 200, first_claim.json)
            self.assertEqual(replay.json, first_claim.json)
            self.assertEqual(first_claim.json["result"]["reward_copper"], 15)
            after = player["client"].get(player["url"] + "/state").json["state"]["currency"]["copper_total"]
            self.assertEqual(after - before, 15)
        self.assertEqual(self.rows("SELECT delta_copper, reason_code FROM currency_ledger WHERE reason_code='party_quest.claim' ORDER BY character_id"),
                         [(15, "party_quest.claim"), (15, "party_quest.claim")])

    def test_cancel_and_failure_never_issue_rewards(self):
        started = self.start()
        self.assertEqual(started.status_code, 200, started.json)
        party = self.party()["party"]
        cancelled = self.party_action(
            self.captain, "party.quest.cancel", {"party_quest_id": started.json["result"]["party_quest_id"]},
            "cancel-party-quest", party["version"],
        )
        self.assertEqual(cancelled.status_code, 200, cancelled.json)
        denied = self.game_action(
            self.member_a, "party.quest.claim", {"party_quest_id": started.json["result"]["party_quest_id"]},
            "claim-cancelled-party-quest",
        )
        self.assertEqual(denied.status_code, 409)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM currency_ledger WHERE reason_code='party_quest.claim'"), [(0,)])

        started_again = self.start()
        self.assertEqual(started_again.status_code, 200, started_again.json)
        with closing(main.connect_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            self.assertTrue(fail_party_quest(connection, started_again.json["result"]["party_quest_id"], "test-failed-at"))
            connection.commit()
        denied = self.game_action(
            self.member_b, "party.quest.claim", {"party_quest_id": started_again.json["result"]["party_quest_id"]},
            "claim-failed-party-quest",
        )
        self.assertEqual(denied.status_code, 409)
        self.assertEqual(self.rows("SELECT status FROM party_quest_instances ORDER BY started_at, id"),
                         [("cancelled",), ("failed",)])

    def test_simultaneous_claims_by_one_character_credit_once(self):
        started = self.start()
        self.assertEqual(started.status_code, 200, started.json)
        self.explore_river(self.member_a, "race-first")
        self.explore_river(self.member_b, "race-second")
        state = self.member_a["client"].get(self.member_a["url"] + "/state").json["state"]
        body = {"action": "party.quest.claim", "expected_state_version": state["version"],
                "payload": {"party_quest_id": started.json["result"]["party_quest_id"]}}
        barrier = threading.Barrier(2)

        def claim(key):
            with closing(main.connect_db()) as connection:
                barrier.wait(timeout=5)
                try:
                    response = game_service.execute_action(
                        connection, self.member_a["character"]["id"], self.member_a["owner_id"], body, key,
                    )
                    return response["result"]["reward_copper"]
                except GameActionError as error:
                    return error.code

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(list(pool.map(claim, ("parallel-claim-a", "parallel-claim-b"))),
                                  [15, "STATE_VERSION_CONFLICT"])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM currency_ledger WHERE character_id=? AND reason_code='party_quest.claim'",
                                   (self.member_a["character"]["id"],)), [(1,)])

    def test_departure_after_completion_preserves_individual_reward(self):
        started = self.start()
        self.explore_river(self.member_a, "completed-before-leave-a")
        self.explore_river(self.member_b, "completed-before-leave-b")
        party = self.party()["party"]
        departed = self.party_action(self.member_a, "party.leave", {}, "leave-after-task-complete",
                                     party["version"])
        self.assertEqual(departed.status_code, 200, departed.json)
        quests = self.party(self.member_a)["party_quests"]
        self.assertEqual(len(quests), 1)
        self.assertTrue(quests[0]["can_claim"])
        claim = self.game_action(
            self.member_a, "party.quest.claim", {"party_quest_id": started.json["result"]["party_quest_id"]},
            "claim-after-leave-completed-task",
        )
        self.assertEqual(claim.status_code, 200, claim.json)

    def test_last_member_departure_cancels_task_and_removes_join_lock(self):
        for player, key in ((self.member_a, "member-a-leaves-before-solo-task"),
                            (self.member_b, "member-b-leaves-before-solo-task")):
            party = self.party()["party"]
            response = self.party_action(player, "party.leave", {}, key, party["version"])
            self.assertEqual(response.status_code, 200, response.json)
        started = self.start()
        self.assertEqual(started.status_code, 200, started.json)
        party = self.party()["party"]
        response = self.party_action(self.captain, "party.leave", {}, "solo-captain-leave",
                                     party["version"])
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(self.rows("SELECT status FROM party_quest_instances WHERE id=?",
                                   (started.json["result"]["party_quest_id"],)), [("cancelled",)])
        self.assertEqual(self.party(self.member_a)["party_quests"], [])
        replacement_party = self.party_action(self.captain, "party.create", {}, "create-after-task-cancel", 0)
        self.assertEqual(replacement_party.status_code, 200, replacement_party.json)

    def test_departed_member_can_create_an_unrelated_party_while_roster_continues(self):
        started = self.start()
        party = self.party()["party"]
        response = self.party_action(self.member_a, "party.leave", {}, "member-leaves-active-quest",
                                     party["version"])
        self.assertEqual(response.status_code, 200, response.json)
        unrelated = self.party_action(self.member_a, "party.create", {}, "departed-creates-new-party", 0)
        self.assertEqual(unrelated.status_code, 200, unrelated.json)
        self.assertEqual(self.rows("SELECT status FROM party_quest_instances WHERE id=?",
                                   (started.json["result"]["party_quest_id"],)), [("active",)])
        self.assertEqual(self.explore_river(self.member_a, "departed-cannot-progress").json["result"].get(
            "party_quest_progress"), None)


if __name__ == "__main__":
    unittest.main()
