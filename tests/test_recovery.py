"""D06. Health, resources and effect clocks have separate boundaries."""

from unittest.mock import patch

import game_catalog as rules
from recovery_service import apply_condition, auto_recover
from tests.adventure_case import AdventureCase


class RecoveryTest(AdventureCase):
    def health(self, hp, injuries=0):
        self.get()
        with self.db() as db, db:
            db.execute("UPDATE game_states SET hp_current=?, injuries=? WHERE character_id=?", (hp, injuries, self.cid))

    def quote(self, kind):
        return next(q for q in self.snapshot()["recovery"]["rest"] if q["kind"] == kind)

    def test_exact_short_rest_cap_long_refresh_and_noop(self):
        self.health(6, 1)
        self.act("recovery.aid", replay=True)
        self.assertEqual(self.snapshot()["hp"]["current"], 8)
        self.act("recovery.aid", error="RESOURCE_EXHAUSTED")
        for after in (11, 12):
            quote = self.quote("short")
            self.assertEqual(quote["hp_after"], after)
            self.act("rest.start", kind="short", rest_version=quote["rest_version"], replay=True)
            self.assertEqual(self.snapshot()["hp"]["current"], after)
            self.assertEqual(self.snapshot()["recovery"]["resources"][0]["remaining"], 0)
        self.act("rest.start", kind="short", error="ACTION_NOT_ALLOWED")
        quote = self.quote("long")
        self.assertEqual(quote["refresh"][0]["resource_id"], "field-aid")
        self.act("rest.start", kind="long", rest_version=quote["rest_version"])
        self.assertEqual(self.snapshot()["recovery"]["resources"][0]["remaining"], 1)
        self.assertEqual(self.snapshot()["injuries"], 0)
        self.act("rest.start", kind="long", error="ACTION_NOT_ALLOWED")

    def test_strict_threshold_and_free_one_shot_return(self):
        self.travel("river")
        self.health(8)
        policy = {"below_percent": 50, "auto_rest": True}
        result = self.explore_site("lamp-shoal", rounds=3, recovery=policy)
        self.assertEqual(result["hp_after"], 6)
        self.assertEqual(result["run"]["status"], "waiting")
        self.act("adventure.stop", **self.run_keys(result["run"]))
        self.health(7)
        result = self.explore_site("lamp-shoal", rounds=3, recovery=policy)
        self.assertEqual(result["hp_after"], 5)
        self.assertEqual(result["run"]["stop_reason"], "threshold")
        self.assertEqual(result["recovery"]["hp_after"], 12)
        state = self.snapshot()
        self.assertEqual((state["location"]["id"], state["injuries"], state["currency"]["copper_total"]), ("camp", 0, 0))
        self.assertEqual(state["adventure"]["run"]["status"], "stopped")
        self.assertEqual(self.stack("blue-reed")["quantity"], 2)

    def test_full_injuries_zero_health_empty_wallet_and_blocked_route(self):
        self.travel("river")
        self.health(2, 2)
        with patch.dict(rules.TRAVEL_ROUTES, river=set()), patch.dict(rules.TRAVEL_RULES, cost_copper=100):
            outcome = self.explore_site("lamp-shoal", rounds=4, recovery={"auto_rest": True})
            self.assertEqual(outcome["run"]["status"], "stopped")
            self.assertIn("没有可用", outcome["recovery"]["message"])
            self.assertEqual(self.snapshot()["hp"]["current"], 0)
            self.assertEqual(self.snapshot()["injuries"], 3)
            self.act("exploration.start", location_id="river", error="ACTION_NOT_ALLOWED")
            self.act("recovery.return", replay=True)
            self.assertEqual(self.snapshot()["location"]["id"], "camp")
            self.act("rest.start", kind="short")
            self.assertEqual(self.snapshot()["hp"]["current"], 3)
            self.act("exploration.start", location_id="camp", error="ACTION_NOT_ALLOWED")
            self.act("rest.start", kind="long")
            self.assertEqual((self.snapshot()["injuries"], self.snapshot()["hp"]["current"]), (2, 12))
            self.assertEqual(self.snapshot()["currency"]["copper_total"], 0)

    def test_no_spending_or_loop_when_unfunded_unsupplied_or_no_change(self):
        with self.db() as db, db:
            self.snapshot()
            db.execute("BEGIN IMMEDIATE")
            self.assertIn("没有可恢复", auto_recover(db, self.cid, "test")["message"])
        self.travel("river")
        for change in ({"cost_copper": 100}, {"supply_id": "trail-ration"}):
            self.health(7)
            with patch.dict(rules.REST_RULES["long"], change):
                result = self.explore_site("lamp-shoal", rounds=4, recovery={"auto_rest": True, "below_percent": 50})
                self.assertIn("未扣费", result["recovery"]["message"])
                self.assertEqual(self.snapshot()["location"]["id"], "river")
                self.assertEqual(self.snapshot()["hp"]["current"], 5)
                self.assertEqual(self.get("currency-ledger")["entries"], [])

    def test_effects_tick_only_on_their_own_boundaries(self):
        self.health(10)
        with self.db() as db, db:
            apply_condition(db, self.cid, "reed-venom", "swamp")
            apply_condition(db, self.cid, "marsh-fever", "swamp")
        self.act("rest.start", kind="short")
        self.assertEqual([e["remaining"] for e in self.snapshot()["recovery"]["effects"]], [2, 2])
        self.act("rest.start", kind="long")
        self.assertEqual([e["remaining"] for e in self.snapshot()["recovery"]["effects"]], [1, 2])
        self.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.1
        self.explore_site("camp")
        self.assertEqual(self.snapshot()["hp"]["current"], 11)
        self.assertEqual([e["remaining"] for e in self.snapshot()["recovery"]["effects"]], [1, 1])
        self.explore_site("camp")
        self.assertEqual([e["category"] for e in self.snapshot()["recovery"]["effects"]], ["疾病"])

    def test_invalid_threshold_stale_quote_and_failed_cost_are_safe(self):
        self.health(9)
        quote = self.quote("long")
        with patch.dict(rules.REST_RULES["long"], cost_copper=2):
            self.act("rest.start", kind="long", rest_version=quote["rest_version"], error="REST_CHANGED")
            self.act("rest.start", kind="long", rest_version=self.quote("long")["rest_version"],
                     error="ACTION_NOT_ALLOWED")
        site = self.get("sites")["sites"][0]
        for policy in ({"below_percent": -1}, {"below_percent": True}, {"auto_rest": 1}, {"budget": 999}):
            self.act("adventure.start", kind="explore", site_id="camp", recovery=policy,
                     preview_version=site["preview_version"], error="VALIDATION_FAILED")
        self.assertEqual(self.snapshot()["hp"]["current"], 9)
