"""Integration tests for the transactional game action pipeline."""

from __future__ import annotations

import sqlite3
import math
import tempfile
import unittest
from pathlib import Path

import main


def valid_payload():
    return {
        "owner_id": "ignored-after-login",
        "name": "河岸行者",
        "rule_set": "2024",
        "level": 1,
        "species_id": "human",
        "class_id": "fighter",
        "background_id": "soldier",
        "ability_generation": {
            "method": "standard_array",
            "scores": {"str": 15, "dex": 14, "con": 13, "int": 12, "wis": 10, "cha": 8},
        },
        "background_boosts": {"str": 2, "dex": 0, "con": 1, "int": 0, "wis": 0, "cha": 0},
        "choices": {
            "class_skill_ids": ["acrobatics", "perception"],
            "languages": ["common", "dwarvish", "elvish"],
            "origin_feat_id": "savage_attacker",
            "class_feature_selections": {"fighting_style": "defense"},
        },
    }


class GameActionTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.old_database = main.app.config["DATABASE"]
        self.path = Path(self.directory.name) / "game-actions.sqlite3"
        main.app.config.update(TESTING=True, DATABASE=str(self.path))
        main.init_db()
        self.client = main.app.test_client()
        self.client.post("/api/v1/auth/register", json={"username": "adventurer", "password": "test-pass"})
        response = self.client.post("/api/v1/characters", json=valid_payload())
        self.character_id = response.json["character"]["id"]

    def tearDown(self):
        main.app.config["DATABASE"] = self.old_database
        self.directory.cleanup()

    def get_state(self):
        response = self.client.get(f"/api/v1/game/{self.character_id}/state")
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def post_action(self, body, key, token=None):
        headers = {"Idempotency-Key": key}
        if token:
            headers["X-CSRF-Token"] = token
        return self.client.post(
            f"/api/v1/game/{self.character_id}/actions",
            json=body,
            headers=headers,
        )

    def test_action_requires_csrf_token(self):
        state = self.get_state()
        response = self.post_action(
            {"action": "tactic.set", "expected_state_version": state["state"]["version"], "payload": {"tactic_id": "aggressive"}},
            "csrf-required",
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json["error"]["code"], "CSRF_FAILED")

    def test_action_is_idempotent_and_writes_one_log(self):
        state = self.get_state()
        body = {
            "action": "tactic.set",
            "expected_state_version": state["state"]["version"],
            "payload": {"tactic_id": "aggressive"},
        }
        token = state["csrf_token"]
        first = self.post_action(body, "tactic-action-1", token)
        replay = self.post_action(body, "tactic-action-1", token)
        self.assertEqual(first.status_code, 200, first.json)
        self.assertEqual(replay.status_code, 200, replay.json)
        self.assertEqual(replay.json, first.json)
        self.assertEqual(first.json["state_version"], 2)
        self.assertEqual(first.json["result"]["tactic_id"], "aggressive")

        current = self.get_state()
        self.assertEqual(current["state"]["version"], 2)
        self.assertEqual(current["state"]["tactic_id"], "aggressive")
        self.assertEqual(len(current["logs"]), 1)

        with sqlite3.connect(self.path) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM game_action_requests").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM game_logs").fetchone()[0], 1)

    def test_reusing_key_with_different_body_and_stale_version_are_rejected(self):
        state = self.get_state()
        token = state["csrf_token"]
        first_body = {
            "action": "tactic.set",
            "expected_state_version": 1,
            "payload": {"tactic_id": "careful"},
        }
        self.assertEqual(self.post_action(first_body, "tactic-action-2", token).status_code, 200)

        changed_body = {
            "action": "tactic.set",
            "expected_state_version": 2,
            "payload": {"tactic_id": "balanced"},
        }
        conflict = self.post_action(changed_body, "tactic-action-2", token)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json["error"]["code"], "IDEMPOTENCY_KEY_REUSED")

        stale = self.post_action(first_body, "tactic-action-3", token)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json["error"]["code"], "STATE_VERSION_CONFLICT")

    def test_rest_updates_hp_injuries_time_and_log_atomically(self):
        initial = self.get_state()
        maximum = initial["state"]["hp"]["maximum"]
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "UPDATE game_states SET hp_current = ?, injuries = 1, time_of_day = 'night' WHERE character_id = ?",
                (maximum - 3, self.character_id),
            )

        state = self.get_state()
        short = self.post_action(
            {"action": "rest.start", "expected_state_version": 1, "payload": {"kind": "short"}},
            "rest-short-1",
            state["csrf_token"],
        )
        self.assertEqual(short.status_code, 200, short.json)
        self.assertEqual(short.json["result"]["hp_restored"], max(1, math.ceil(maximum * 0.25)))
        self.assertEqual(short.json["result"]["injuries_after"], 1)
        self.assertEqual(short.json["result"]["time_of_day"], "night")

        current = self.get_state()
        long = self.post_action(
            {"action": "rest.start", "expected_state_version": current["state"]["version"], "payload": {"kind": "long"}},
            "rest-long-1",
            current["csrf_token"],
        )
        self.assertEqual(long.status_code, 200, long.json)
        self.assertEqual(long.json["result"]["hp_after"], maximum)
        self.assertEqual(long.json["result"]["injuries_after"], 0)
        self.assertEqual(long.json["result"]["time_of_day"], "day")

        final = self.get_state()
        self.assertEqual(final["state"]["hp"]["current"], maximum)
        self.assertEqual(final["state"]["injuries"], 0)
        self.assertEqual(final["state"]["time_of_day"], "day")
        self.assertEqual(len(final["logs"]), 2)

    def test_rest_is_rejected_when_no_state_change_is_needed(self):
        state = self.get_state()
        response = self.post_action(
            {"action": "rest.start", "expected_state_version": state["state"]["version"], "payload": {"kind": "short"}},
            "rest-noop-1",
            state["csrf_token"],
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json["error"]["code"], "ACTION_NOT_ALLOWED")

    def test_travel_moves_location_and_advances_time(self):
        state = self.get_state()
        response = self.post_action(
            {
                "action": "travel.move",
                "expected_state_version": state["state"]["version"],
                "payload": {"destination_id": "river"},
            },
            "travel-river-1",
            state["csrf_token"],
        )
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json["result"]["destination_id"], "river")
        self.assertEqual(response.json["result"]["travel_minutes"], 30)
        self.assertEqual(response.json["result"]["cost_copper"], 0)
        self.assertEqual(response.json["result"]["time_of_day"], "night")

        current = self.get_state()
        self.assertEqual(current["state"]["location"]["id"], "river")
        self.assertEqual(current["state"]["time_of_day"], "night")
        self.assertEqual(len(current["logs"]), 1)

    def test_travel_rejects_unknown_destination_and_level_locked_location(self):
        state = self.get_state()
        unknown = self.post_action(
            {
                "action": "travel.move",
                "expected_state_version": state["state"]["version"],
                "payload": {"destination_id": "unknown-place"},
            },
            "travel-unknown-1",
            state["csrf_token"],
        )
        self.assertEqual(unknown.status_code, 404)
        self.assertEqual(unknown.json["error"]["code"], "CONTENT_NOT_FOUND")

        locked = self.post_action(
            {
                "action": "travel.move",
                "expected_state_version": state["state"]["version"],
                "payload": {"destination_id": "tower"},
            },
            "travel-tower-1",
            state["csrf_token"],
        )
        self.assertEqual(locked.status_code, 409)
        self.assertEqual(locked.json["error"]["code"], "ACTION_NOT_ALLOWED")
        self.assertEqual(self.get_state()["state"]["version"], 1)


if __name__ == "__main__":
    unittest.main()
