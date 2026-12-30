"""Single-player NPC combat and immutable turn settlement."""

from __future__ import annotations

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
from battle_service import _strike
from tests.battle_fixture import BATTLE_ENCOUNTERS

with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, DUNGEON_DB_PATH=str(Path(tmp) / "import.db")):
    import main
    from tests.test_game_actions import valid_payload


class BattleTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = str(Path(directory.name) / "battle.db")
        self.old_database = main.app.config["DATABASE"]
        self.old_random = main.app.config.get("GAME_RANDOM_SOURCE")
        main.app.config.update(TESTING=True, DATABASE=self.database, GAME_RANDOM_SOURCE=None)
        self.catalog_patch = patch.dict(catalog.BATTLE_ENCOUNTERS, deepcopy(BATTLE_ENCOUNTERS), clear=True)
        self.catalog_patch.start()
        self.addCleanup(self.catalog_patch.stop)
        self.addCleanup(self._restore_config)
        main.init_db()
        self.client = main.app.test_client()
        self.assertEqual(
            self.client.post("/api/v1/auth/register", json={"username": "battle_user", "password": "test-pass"}).status_code,
            201,
        )
        self.character = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]
        self.cid = self.character["id"]
        self.url = f"/api/v1/game/{self.cid}"

    def _restore_config(self):
        main.app.config["DATABASE"] = self.old_database
        if self.old_random is None:
            main.app.config.pop("GAME_RANDOM_SOURCE", None)
        else:
            main.app.config["GAME_RANDOM_SOURCE"] = self.old_random

    def rows(self, sql, parameters=()):
        with closing(main.connect_db()) as connection:
            return [tuple(row) for row in connection.execute(sql, parameters)]

    def state(self):
        response = self.client.get(self.url + "/state")
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def battle(self, query=""):
        response = self.client.get(self.url + "/battle" + query)
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def action(self, name, version, payload, key, *, random=None):
        if random is not None:
            main.app.config["GAME_RANDOM_SOURCE"] = random
        token = self.state()["csrf_token"]
        return self.client.post(
            self.url + "/actions",
            json={"action": name, "expected_state_version": version, "payload": payload},
            headers={"X-CSRF-Token": token, "Idempotency-Key": key},
        )

    def start(self, encounter_id="camp-sparring", version=None, key="start"):
        if version is None:
            version = self.state()["state"]["version"]
        preview = self.battle()["encounters"]
        encounter = next(item for item in preview if item["encounter_id"] == encounter_id)
        return self.action(
            "battle.start", version,
            {"encounter_id": encounter_id, "encounter_version": encounter["encounter_version"]},
            key,
        )

    def test_read_only_battle_preview_is_scoped_and_does_not_initialize_state(self):
        response = self.client.get(self.url + "/battle")
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual([item["encounter_id"] for item in response.json["encounters"]], ["camp-sparring"])
        self.assertEqual(response.json["state_version"], 1)
        self.assertTrue(response.cache_control.no_store)
        self.assertEqual(self.rows("SELECT * FROM game_states"), [])
        other = main.app.test_client()
        self.assertEqual(other.get(self.url + "/battle").status_code, 401)
        other.post("/api/v1/auth/register", json={"username": "other_battle", "password": "test-pass"})
        self.assertEqual(other.get(self.url + "/battle").status_code, 404)
        catalog.BATTLE_ENCOUNTERS.clear()
        self.assertEqual(self.battle(), {"state_version": 1, "battle": None, "encounters": []})

    def test_report_is_owner_scoped_read_only_and_contains_persisted_action_details(self):
        self.start()
        attack = self.action(
            "battle.attack", 2, {"battle_id": "1", "battle_version": 1}, "report-attack",
            random=iter((0.95, 0.5, 0.0)).__next__,
        )
        self.assertEqual(attack.status_code, 200, attack.json)
        before = {
            table: self.rows(f"SELECT * FROM {table}")
            for table in ("game_states", "battle_sessions", "battle_participants", "battle_events",
                          "game_logs", "game_action_requests")
        }
        response = self.client.get(self.url + "/battle/1/report?limit=1")
        self.assertEqual(response.status_code, 200, response.json)
        self.assertTrue(response.cache_control.no_store)
        self.assertEqual(response.json["state_version"], 3)
        self.assertEqual(response.json["battle_id"], "1")
        self.assertEqual(response.json["next_cursor"], "2")
        event = response.json["events"][0]
        self.assertEqual((event["version"], event["action"]), (2, "battle.attack"))
        self.assertEqual([(strike["actor"], strike["hit"], strike["damage"])
                          for strike in event["detail"]["strikes"]],
                         [("player", True, 4), ("npc", False, 0)])
        self.assertNotIn("action_event_id", event)
        self.assertEqual(before, {
            table: self.rows(f"SELECT * FROM {table}")
            for table in before
        })

        other = main.app.test_client()
        self.assertEqual(other.get(self.url + "/battle/1/report").status_code, 401)
        other.post("/api/v1/auth/register", json={"username": "report_other", "password": "test-pass"})
        self.assertEqual(other.get(self.url + "/battle/1/report").status_code, 404)
        second = self.client.post("/api/v1/characters", json=valid_payload())
        self.assertEqual(second.status_code, 201, second.json)
        second_url = "/api/v1/game/" + second.json["character"]["id"]
        self.assertEqual(self.client.get(second_url + "/battle/1/report").status_code, 404)
        self.assertEqual(self.client.get(self.url + "/battle/999/report").status_code, 404)

    def test_report_rejects_invalid_battle_ids_parameters_and_stale_cursors(self):
        self.start()
        for path in (
            "/battle/0/report", "/battle/01/report", "/battle/not-a-number/report",
            "/battle/1/report?limit=0", "/battle/1/report?limit=101",
            "/battle/1/report?limit=1&limit=2", "/battle/1/report?before=",
            "/battle/1/report?before=0", "/battle/1/report?before=99",
            "/battle/1/report?after=1", "/battle/1/report?before=1&before=1",
        ):
            with self.subTest(path=path):
                response = self.client.get(self.url + path)
                self.assertEqual(response.status_code, 422, response.json)
                self.assertEqual(response.json["error"]["code"], "VALIDATION_FAILED")

    def test_report_paging_stays_stable_when_newer_events_are_appended(self):
        self.start()
        for index, (state_version, battle_version) in enumerate(((2, 1), (3, 2), (4, 3)), start=1):
            response = self.action(
                "battle.attack", state_version,
                {"battle_id": "1", "battle_version": battle_version}, f"page-miss-{index}",
                random=iter((0.0, 0.0)).__next__,
            )
            self.assertEqual(response.status_code, 200, response.json)
            self.assertEqual(response.json["result"]["status"], "active")

        first = self.client.get(self.url + "/battle/1/report?limit=2")
        self.assertEqual([event["version"] for event in first.json["events"]], [4, 3])
        self.assertEqual(first.json["next_cursor"], "3")
        newer = self.action(
            "battle.attack", 5, {"battle_id": "1", "battle_version": 4}, "page-miss-4",
            random=iter((0.0, 0.0)).__next__,
        )
        self.assertEqual(newer.status_code, 200, newer.json)
        last = self.client.get(self.url + "/battle/1/report?limit=2&before=3")
        self.assertEqual([event["version"] for event in last.json["events"]], [2, 1])
        self.assertIsNone(last.json["next_cursor"])

    def test_start_freezes_definition_and_requires_current_location_and_hp(self):
        started = self.start()
        self.assertEqual(started.status_code, 200, started.json)
        result = started.json["result"]
        self.assertEqual((result["status"], result["battle_version"], result["round"]), ("active", 1, 1))
        self.assertEqual(started.json["state_version"], 2)
        view = self.battle()
        self.assertEqual(view["battle"]["turn"], "player")
        self.assertEqual(view["battle"]["participants"]["npc"]["hp_current"], 8)
        self.assertEqual(self.rows("SELECT status, turn, version FROM battle_sessions"), [("active", "player", 1)])
        self.assertEqual(self.rows("SELECT version, action FROM battle_events"), [(1, "battle.start")])
        catalog.BATTLE_ENCOUNTERS.clear()
        self.assertEqual(self.battle()["battle"]["encounter_id"], "camp-sparring")
        self.assertEqual(self.battle()["encounters"], [])
        self.assertEqual(self.action("battle.start", 2, {"encounter_id": "camp-sparring", "encounter_version": "bad"}, "again").status_code, 409)

    def test_attack_resolves_player_and_npc_turns_and_replays_without_rerolling(self):
        self.start()
        rolls = iter((0.95, 0.5, 0.0))
        first = self.action("battle.attack", 2, {"battle_id": "1", "battle_version": 1}, "attack-1", random=lambda: next(rolls))
        self.assertEqual(first.status_code, 200, first.json)
        self.assertEqual(first.json["state_version"], 3)
        result = first.json["result"]
        self.assertEqual((result["status"], result["battle_version"], result["round"]), ("active", 2, 1))
        self.assertEqual([(strike["actor"], strike["hit"], strike["damage"]) for strike in result["strikes"]],
                         [("player", True, 4), ("npc", False, 0)])
        self.assertEqual(self.battle()["battle"]["participants"]["npc"]["hp_current"], 4)
        self.assertEqual(self.rows("SELECT version FROM battle_events ORDER BY version"), [(1,), (2,)])

        replay = self.action("battle.attack", 2, {"battle_id": "1", "battle_version": 1}, "attack-1",
                             random=lambda: self.fail("replay must not roll"))
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json, first.json)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM battle_events"), [(2,)])

        second_rolls = iter((0.95, 0.9, 0.0))
        second = self.action("battle.attack", 3, {"battle_id": "1", "battle_version": 2}, "attack-2",
                             random=lambda: next(second_rolls))
        self.assertEqual(second.status_code, 200, second.json)
        self.assertEqual(second.json["result"]["status"], "won")
        self.assertEqual(second.json["state_version"], 4)
        self.assertIsNone(self.battle()["battle"]["turn"])
        self.assertEqual(self.battle()["battle"]["participants"]["npc"]["hp_current"], 0)
        self.assertEqual(self.rows("SELECT active_battle_id FROM game_states"), [(None,)])
        self.assertEqual(self.rows("SELECT status, turn, version FROM battle_sessions"), [("won", None, 3)])

    def test_nat_one_misses_nat_twenty_hits_and_resistance_halves_damage(self):
        actor = {"role": "player", "attack_bonus": 100, "damage_die": 6, "damage_type": "钝击"}
        target = {"role": "npc", "armor_class": 1, "hp_current": 8, "hp_temporary": 0, "resistant": 0}
        self.assertFalse(_strike(actor, target, iter((0.0, 0.9)).__next__)["hit"])
        target = {"role": "npc", "armor_class": 30, "hp_current": 8, "hp_temporary": 0, "resistant": 0}
        critical = _strike(actor, target, iter((0.95, 0.0)).__next__)
        self.assertTrue(critical["hit"])
        self.assertEqual(critical["damage"], 1)
        target = {"role": "npc", "armor_class": 1, "hp_current": 8, "hp_temporary": 0, "resistant": 1}
        resistant = _strike(actor, target, iter((0.95, 0.5)).__next__)
        self.assertEqual((resistant["damage_roll"], resistant["damage"], resistant["resisted"]), (4, 2, True))

    def test_player_defeat_ends_battle_and_keeps_down_state(self):
        self.state()
        with closing(main.connect_db()) as connection:
            connection.execute("UPDATE game_states SET hp_current=1 WHERE character_id=?", (self.cid,))
            connection.commit()
        self.assertEqual(self.start().status_code, 200)
        response = self.action(
            "battle.attack", 2, {"battle_id": "1", "battle_version": 1}, "defeat",
            random=iter((0.0, 0.95, 0.9)).__next__,
        )
        self.assertEqual(response.status_code, 200, response.json)
        result = response.json["result"]
        self.assertEqual(result["status"], "lost")
        self.assertEqual([strike["actor"] for strike in result["strikes"]], ["player", "npc"])
        self.assertEqual(result["strikes"][1]["hp_lost"], 1)
        self.assertEqual(self.rows("SELECT hp_current, active_battle_id FROM game_states"), [(0, None)])
        self.assertEqual(self.rows("SELECT status, turn FROM battle_sessions"), [("lost", None)])
        self.assertEqual(self.action(
            "battle.attack", 3, {"battle_id": "1", "battle_version": 2}, "after-defeat",
        ).json["error"]["code"], "ACTION_NOT_ALLOWED")

    def test_client_cannot_submit_final_values_and_active_battle_blocks_other_actions(self):
        self.start()
        for payload in (
            {"battle_id": "1", "battle_version": 1, "die": 20},
            {"battle_id": "1", "battle_version": 1, "damage": 999},
            {"battle_id": "1", "battle_version": 1, "target_hp": 0},
        ):
            response = self.action("battle.attack", 2, payload, "invalid-" + next(iter(payload.keys())))
            self.assertEqual(response.status_code, 422, response.json)
        blocked = self.action("travel.move", 2, {"destination_id": "river"}, "blocked")
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.json["error"]["code"], "BATTLE_IN_PROGRESS")
        self.assertEqual(self.rows("SELECT version FROM battle_events"), [(1,)])

    def test_stale_turn_and_concurrent_attack_only_allow_one_settlement(self):
        self.start()
        body = {"action": "battle.attack", "expected_state_version": 2,
                "payload": {"battle_id": "1", "battle_version": 1}}
        barrier = threading.Barrier(2)

        def attempt(key):
            with closing(main.connect_db()) as connection:
                barrier.wait(timeout=5)
                return game_service.execute_action(
                    connection, self.cid, self.character["owner_id"], body, key,
                    random_source=iter((0.95, 0.5, 0.0)).__next__,
                )

        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(attempt, key) for key in ("parallel-1", "parallel-2")]
            results = []
            errors = []
            for future in futures:
                try:
                    results.append(future.result())
                except Exception as error:
                    errors.append(error)
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        self.assertEqual(getattr(errors[0], "code", None), "STATE_VERSION_CONFLICT")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM battle_events"), [(2,)])
        self.assertEqual(self.rows("SELECT state_version FROM game_states"), [(3,)])

    def test_failed_log_rolls_back_battle_rows_and_state(self):
        before = self.state()
        encounter = self.battle()["encounters"][0]
        body = {
            "action": "battle.start", "expected_state_version": 1,
            "payload": {"encounter_id": encounter["encounter_id"], "encounter_version": encounter["encounter_version"]},
        }
        with closing(main.connect_db()) as connection:
            with patch.object(game_service, "_write_action_log", side_effect=RuntimeError("log failed")):
                with self.assertRaisesRegex(RuntimeError, "log failed"):
                    game_service.execute_action(
                        connection, self.cid, self.character["owner_id"], body, "rollback",
                    )
        self.assertEqual(self.state()["state"], before["state"])
        self.assertEqual(self.rows("SELECT * FROM battle_sessions"), [])
        self.assertEqual(self.rows("SELECT * FROM battle_participants"), [])
        self.assertEqual(self.rows("SELECT * FROM battle_events"), [])
        self.assertEqual(self.rows("SELECT * FROM game_action_requests"), [])

    def test_invalid_roll_after_player_hit_rolls_back_both_strikes_and_replay_record(self):
        self.assertEqual(self.start().status_code, 200)
        before = self.state(), self.battle()
        rolls = iter((0.95, 0.5, float("nan")))
        response = self.action(
            "battle.attack", 2, {"battle_id": "1", "battle_version": 1}, "bad-roll",
            random=rolls.__next__,
        )
        self.assertEqual(response.status_code, 500, response.json)
        self.assertEqual((self.state(), self.battle()), before)
        self.assertEqual(self.rows("SELECT version FROM battle_events"), [(1,)])
        self.assertEqual(self.rows(
            "SELECT COUNT(*) FROM game_action_requests WHERE idempotency_key='bad-roll'"
        ), [(0,)])
