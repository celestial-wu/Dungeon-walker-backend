"""An encounter, its final strike and the associated delivery must agree forever."""

import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch, Mock

import game_catalog as rules
import game_service
from app_factory import create_app
from game_errors import GameActionError
from inventory_service import grant_inventory_item
from tests.adventure_case import AdventureCase


class EncounterTest(AdventureCase):
    def unlock(self):
        self.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.1
        self.travel("river")
        self.explore_site("lamp-shoal")
        self.explore_site("lamp-shoal")
        self.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.91

    def turn(self, kind, **kw):
        battle = self.get("battle")["battle"]
        return self.act("battle." + kind, battle_id=battle["battle_id"],
                        battle_version=battle["battle_version"], replay=True, **kw)

    def prepare(self, hp=4, wrap=True):
        self.get()
        with self.db() as db, db:
            db.execute("UPDATE game_states SET hp_current=? WHERE character_id=?", (hp, self.cid))
            if wrap:
                grant_inventory_item(db, self.cid, "reed-wrap", 1, "supply")

    def test_on_due_stop_locks_and_reconnect_resumes_same_frozen_battle(self):
        self.unlock()
        self.travel("camp")
        quest = next(q for q in self.get("quests")["quests"] if q["quest_id"] == "river-lantern")
        self.act("quest.accept", quest_id="river-lantern", quest_version=quest["quest_version"])
        self.travel("river")
        run = self.explore_site("old-ferry", rounds=5, resolve=False)
        self.now += 7200
        with patch.dict(rules.BATTLE_ENCOUNTERS["reed-crab"], hp=99):
            opened = self.act("adventure.stop", replay=True, **self.run_keys(run))
        self.assertEqual(opened["participants"]["npc"]["hp_current"], 7)
        self.assertEqual(opened["run"]["status"], "battle")
        self.assertEqual(self.snapshot()["active_battle_id"], opened["battle_id"])
        self.assertEqual(self.snapshot()["guide"]["quests"][0]["objectives"][0]["progress"], 0)
        self.assertEqual(self.snapshot()["character"]["experience_points"], 24)
        self.assertEqual(self.get("sites")["sites"][1]["progress"], 0)
        for action in ("travel.move", "rest.start", "battle.start", "inventory.use", "tactic.set",
                       "adventure.resolve", "adventure.stop", "exploration.start", "recovery.aid"):
            self.act(action, error="BATTLE_IN_PROGRESS")
        first = self.turn("attack")
        self.assertEqual(first["status"], "active")
        old = self.get("battle")
        app = create_app()
        app.secret_key = self.app.secret_key
        app.config.update(TESTING=True, GAME_CLOCK=lambda: self.now, GAME_RANDOM_SOURCE=lambda: 0.91)
        client = app.test_client()
        with self.client.session_transaction() as a, client.session_transaction() as b:
            b.update(a)
        self.client = client
        self.assertEqual(self.get("battle"), old)
        self.act("battle.auto", battle_id=first["battle_id"], battle_version=1, error="BATTLE_TURN_CONFLICT")
        before = self.snapshot()["version"]
        with patch.dict(rules.EXPLORATION_ITEM_REWARDS, clear=True):
            won = self.turn("attack")
        self.assertEqual(won["run"]["stop_reason"], "requested")
        self.assertEqual(won["settlement"]["quest_progress"][0]["progress"], 1)
        self.assertEqual(self.snapshot()["version"], before + 1)
        self.assertEqual(self.snapshot()["character"]["experience_points"], 60)
        self.assertEqual(self.stack("silver-scrap")["quantity"], 3)
        self.assertEqual(self.get("battle/1/report")["events"][0]["detail"], won)
        self.assertIsNone(self.get("sites")["sites"][1]["encounter"])
        self.assertFalse(self.explore_site("old-ferry")["site_progress"]["first_completion"])
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM battle_sessions").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT status FROM adventure_rounds WHERE battle_id=1").fetchone()[0], "settled")

    def test_distinct_strategies_at_one_third_and_manual_item_checks(self):
        self.unlock()
        self.prepare()
        self.act("tactic.set", tactic_id="careful")
        self.explore_site("old-ferry")
        die = self.app.config["GAME_RANDOM_SOURCE"] = Mock(return_value=0)
        fled = self.turn("auto")
        die.assert_not_called()
        self.assertEqual((fled["decision"]["action"], fled["status"]), ("flee", "fled"))
        self.assertEqual(self.get("battle")["battle"]["status"], "fled")
        self.assertEqual(self.stack("reed-wrap")["quantity"], 1)
        self.act("tactic.set", tactic_id="aggressive")
        self.explore_site("old-ferry")
        self.assertEqual(self.turn("auto")["decision"]["action"], "attack")
        self.assertEqual(self.stack("reed-wrap")["quantity"], 1)
        self.turn("flee")
        self.act("tactic.set", tactic_id="balanced")
        self.explore_site("old-ferry")
        with patch.dict(rules.ITEM_USE_RULES["reed-wrap"], heal_hp=99):
            used = self.turn("auto")
        self.assertEqual(used["decision"]["action"], "use")
        self.assertIn("低于一半", used["message"])
        self.assertEqual(used["consumed"]["hp_gained"], 3)
        self.assertEqual(self.snapshot()["hp"]["current"], 7)
        self.turn("use", error="ACTION_NOT_ALLOWED")
        self.turn("flee")
        self.prepare(5, False)
        self.explore_site("old-ferry")
        move = self.turn("auto")
        self.assertIn("没有可用敷料", move["decision"]["skipped"][0]["reason"])
        self.assertEqual(move["decision"]["action"], "attack")
        self.turn("flee")
        self.assertEqual(self.snapshot()["character"]["experience_points"], 24)
        self.assertEqual(self.get("sites")["sites"][1]["progress"], 0)

    def test_full_bag_on_last_strike_delivers_once_even_when_two_tabs_race(self):
        self.unlock()
        self.explore_site("old-ferry", rounds=3)
        first = self.turn("attack")
        body = {"action": "battle.attack", "expected_state_version": self.snapshot()["version"],
                "payload": {"battle_id": first["battle_id"], "battle_version": 2}}
        with self.db() as db:
            owner = db.execute("SELECT owner_id FROM characters WHERE id=?", (self.cid,)).fetchone()[0]
        barrier = threading.Barrier(2)
        die = Mock(return_value=0.91)

        def finish(key):
            with self.db() as db:
                barrier.wait(timeout=5)
                try:
                    return game_service.execute_action(db, self.cid, owner, body, key, random_source=die,
                                                       clock=lambda: self.now)["result"]["status"]
                except GameActionError as error:
                    return error.code
        with patch.dict(rules.INVENTORY_RULES, max_stacks=1), ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(finish, ["strike1", "strike2"]), ["won", "STATE_VERSION_CONFLICT"])
        self.assertEqual(die.call_count, 2)
        result = self.get("battle")["battle"]["last_event"]
        self.assertEqual(result["settlement"]["item_reward"]["destination"], "mail")
        self.assertEqual(result["run"]["stop_reason"], "encounter")
        self.assertEqual(self.snapshot()["guide"]["outstanding"], {"mail": 1})
        self.assertEqual(self.snapshot()["character"]["experience_points"], 60)
        self.act("mail.claim", mail_id=result["settlement"]["item_reward"]["mail_id"], replay=True)
        self.assertEqual(self.stack("silver-scrap")["quantity"], 3)

    def test_defeat_preserves_damage_and_supplies_can_recover_and_challenge_again(self):
        self.unlock()
        self.prepare(2)
        self.explore_site("old-ferry")
        self.assertEqual(self.turn("use")["consumed"]["remaining"], 0)
        self.assertEqual(self.snapshot()["hp"]["current"], 1)
        self.assertEqual(self.turn("attack")["status"], "lost")
        self.assertEqual(self.snapshot()["hp"]["current"], 0)
        self.assertEqual(self.snapshot()["character"]["experience_points"], 24)
        self.assertEqual(self.get("sites")["sites"][1]["progress"], 0)
        self.act("recovery.return")
        self.act("rest.start", kind="long")
        self.travel("river")
        self.assertEqual(self.explore_site("old-ferry")["status"], "active")

    def test_practice_and_spoofing_cannot_claim_exploration_loot(self):
        self.unlock()
        foe = self.get("battle")["encounters"][0]
        args = {k: foe[k] for k in ("encounter_id", "encounter_version")}
        self.act("battle.start", **args, site_id="old-ferry", error="VALIDATION_FAILED")
        self.act("battle.start", **args)
        self.turn("auto", rule="heal", error="VALIDATION_FAILED")
        self.turn("use", error="ACTION_NOT_ALLOWED")
        self.turn("attack")
        self.assertNotIn("settlement", self.turn("attack"))
        self.assertEqual(self.snapshot()["character"]["experience_points"], 24)
        self.assertEqual(self.get("sites")["sites"][1]["progress"], 0)

    def test_rollback_of_final_strike_leaves_turn_and_rewards_intact(self):
        self.unlock()
        self.explore_site("old-ferry")
        first = self.turn("attack")
        before = self.snapshot(), self.get("battle")
        with self.db() as db:
            owner = db.execute("SELECT owner_id FROM characters WHERE id=?", (self.cid,)).fetchone()[0]
            with patch.object(game_service, "_write_action_log", side_effect=RuntimeError("log failed")):
                with self.assertRaises(RuntimeError):
                    game_service.execute_action(db, self.cid, owner, {
                        "action": "battle.attack", "expected_state_version": before[0]["version"],
                        "payload": {"battle_id": first["battle_id"], "battle_version": 2}}, "fail",
                        random_source=lambda: 0.91)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reward_deliveries").fetchone()[0], 2)
        self.assertEqual(before, (self.snapshot(), self.get("battle")))
        self.assertEqual(self.turn("attack")["status"], "won")
