"""D04. No sleeps, sockets or local-clock authority."""

import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

import game_catalog as rules
from app_factory import create_app
from game_errors import GameActionError
from game_service import execute_action
from tests.adventure_case import AdventureCase


class AdventureRunsTest(AdventureCase):
    def begin(self, count=1):
        site = self.snapshot()["adventure"]["sites"][0]
        return self.act("adventure.start", kind="explore", site_id=site["site_id"], rounds=count,
                        preview_version=site["preview_version"], replay=True)["run"]

    def due(self, run, action="adventure.resolve"):
        self.now = run["due_at"] / 1000
        return self.act(action, **self.run_keys(run), replay=True)

    def test_server_only_clock_single_round_and_idempotent_after_reconnect(self):
        die = self.app.config["GAME_RANDOM_SOURCE"] = Mock(return_value=0)
        run = self.begin()
        self.assertEqual((run["round_limit"], run["round_no"]), (1, 1))
        self.now += run["duration_seconds"] - 0.001
        self.act("adventure.resolve", **self.run_keys(run), error="ROUND_NOT_DUE")
        self.act("adventure.resolve", **self.run_keys(run), now=10**14, error="VALIDATION_FAILED")
        self.now += 60
        self.assertEqual(self.snapshot()["adventure"]["run"], run)
        self.assertEqual(self.snapshot()["character"]["experience_points"], 0)
        die.assert_not_called()
        result = self.act("adventure.resolve", replay=True, **self.run_keys(run))
        self.assertEqual(result["run"]["status"], "completed")
        self.act("adventure.resolve", **self.run_keys(run), error="RUN_CHANGED")
        self.assertEqual(self.snapshot()["character"]["experience_points"], 10)
        die.assert_called_once()

    def test_cancel_before_boundary_and_stop_at_exact_boundary(self):
        run = self.begin(5)
        self.now = (run["due_at"] - 1) / 1000
        result = self.act("adventure.stop", replay=True, **self.run_keys(run))
        self.assertEqual(result["run"]["stop_reason"], "cancelled")
        self.assertEqual(self.snapshot()["character"]["experience_points"], 0)
        run = self.begin(5)
        self.assertEqual(self.due(run, "adventure.stop")["run"]["stop_reason"], "requested")
        self.assertEqual(self.snapshot()["character"]["experience_points"], 15)

    def test_continuous_stop_retains_first_round_and_budget_is_bounded(self):
        run = self.begin(5)
        second = self.due(run)["run"]
        self.assertEqual(second["round_no"], 2)
        self.act("adventure.stop", **self.run_keys(second))
        self.assertEqual(self.snapshot()["character"]["experience_points"], 15)
        run = self.begin(10)
        self.now += 7200
        for _ in range(3):
            run = self.act("adventure.resolve", **self.run_keys(run))["run"]
        self.assertEqual(run["stop_reason"], "offline_limit")
        self.assertEqual(self.snapshot()["character"]["experience_points"], 60)

    def test_legacy_client_cannot_instantly_finish_or_start_another_action(self):
        run = self.act("exploration.start", location_id="camp", finish=False)["run"]
        for action in ("exploration.start", "adventure.start", "rest.start", "battle.start", "inventory.drop",
                       "quest.accept", "travel.move", "income.start", "tactic.set"):
            self.act(action, error="ADVENTURE_IN_PROGRESS")
        self.assertEqual(self.get("inventory")["total_stacks"], 0)
        self.due(run)
        work = self.act("income.start", activity_id="check-lamps", finish=False)["run"]
        self.assertEqual(self.snapshot()["currency"]["copper_total"], 0)
        with patch.dict(rules.INCOME_ACTIVITIES["check-lamps"], dc=1000, reward_copper=3000):
            self.assertEqual(self.due(work)["reward_copper"], 6)
        self.assertEqual(self.snapshot()["currency"]["copper_total"], 6)

    def test_restart_reopens_identical_terms_even_after_content_edit(self):
        self.travel("river")
        run = self.begin()
        self.now += 3600
        restarted = create_app()
        restarted.secret_key = self.app.secret_key
        restarted.config.update(TESTING=True, GAME_CLOCK=lambda: self.now, GAME_RANDOM_SOURCE=lambda: 0.75)
        client = restarted.test_client()
        with self.client.session_transaction() as old, client.session_transaction() as new:
            new.update(old)
        self.client = client
        with patch.dict(rules.EXPLORATION_RULES["river"], results=[]), patch.dict(
                rules.EXPLORATION_ITEM_REWARDS, clear=True):
            self.assertEqual(self.snapshot()["adventure"]["run"], run)
            self.act("adventure.resolve", **self.run_keys(run), replay=True)
        self.assertEqual(self.stack("blue-reed")["quantity"], 1)
        self.assertEqual(self.snapshot()["character"]["experience_points"], 18)

    def test_two_tabs_stop_and_resolve_only_one_roll(self):
        run = self.begin()
        self.now = run["due_at"] / 1000
        barrier = threading.Barrier(2)
        die = Mock(return_value=0)
        with self.db() as db:
            owner = db.execute("SELECT owner_id FROM characters WHERE id=?", (self.cid,)).fetchone()[0]

        def submit(action):
            with self.db() as db:
                barrier.wait(timeout=5)
                try:
                    execute_action(db, self.cid, owner, {"action": action, "payload": self.run_keys(run),
                                   "expected_state_version": 2}, action, random_source=die, clock=lambda: self.now)
                    return "ok"
                except GameActionError as error:
                    return error.code
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(submit, ("adventure.stop", "adventure.resolve")),
                                  ["ok", "STATE_VERSION_CONFLICT"])
        die.assert_called_once()
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM adventure_rounds WHERE status='settled'").fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_reject_stale_terms_forged_limits_and_roll_back_snapshot(self):
        site = self.snapshot()["adventure"]["sites"][0]
        for count in (False, 0, 11, 3.5, "1"):
            self.act("adventure.start", kind="explore", site_id=site["site_id"], rounds=count,
                     preview_version=site["preview_version"], error="VALIDATION_FAILED")
        self.act("adventure.start", kind="explore", site_id=site["site_id"],
                 preview_version="old", error="SITE_CHANGED")
        work = self.get("economy")["activities"][0]
        with patch.dict(rules.INCOME_ACTIVITIES["check-lamps"], duration_seconds=10):
            self.act("adventure.start", kind="income", activity_id=work["id"], rounds=2,
                     preview_version=work["activity_version"], error="INCOME_ACTIVITY_CHANGED")
        self.assertIsNone(self.snapshot()["adventure"]["run"])
