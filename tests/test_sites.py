"""D05. Discovery, saved progress, unlock idempotency, pricing and return paths."""

from unittest.mock import patch

import game_catalog as rules
from tests.adventure_case import AdventureCase


class SiteTest(AdventureCase):
    def sites(self):
        return {s["site_id"]: s for s in self.get("sites")["sites"]}

    def test_independent_tracks_and_one_time_discovery(self):
        self.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.1
        self.travel("river")
        a, b = self.sites().values()
        self.assertNotEqual(a["risk"], b["risk"])
        self.assertNotEqual(a["drops"], b["drops"])
        self.assertFalse(b["discovered"])
        self.act("adventure.start", kind="explore", site_id="old-ferry", rounds=1,
                 preview_version=b["preview_version"], error="ACTION_NOT_ALLOWED")
        self.assertEqual(self.explore_site("lamp-shoal")["site_progress"]["after"], 50)
        self.travel("camp")
        self.travel("river")
        self.assertEqual(self.sites()["lamp-shoal"]["progress"], 50)
        second = self.explore_site("lamp-shoal")
        self.assertTrue(second["site_progress"]["first_completion"])
        self.assertEqual(second["site_progress"]["unlocked"], ["旧渡台"])
        self.assertTrue(self.sites()["old-ferry"]["available"])
        third = self.explore_site("lamp-shoal")
        self.assertFalse(third["site_progress"]["first_completion"])
        self.assertEqual(third["site_progress"]["unlocked"], [])
        self.assertEqual(self.stack("blue-reed")["quantity"], 3)
        self.assertEqual(self.sites()["old-ferry"]["progress"], 0)
        with self.db() as db:
            tracker = db.execute("SELECT * FROM site_progress WHERE site_id='lamp-shoal'").fetchone()
            unlock = db.execute("SELECT * FROM site_progress_events WHERE first_completion=1").fetchall()
            self.assertEqual(len(unlock), 1)
            self.assertEqual(tracker["first_complete_event_id"], unlock[0]["event_id"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM site_progress_events").fetchone()[0], 3)

    def test_legacy_logs_do_not_seed_sites_and_level_checked_before_start(self):
        self.travel("river")
        with self.db() as db, db:
            db.execute("""INSERT INTO game_logs(character_id,event_id,event_type,location_id,message,created_at)
                          VALUES (?, 'legacy', 'system', 'river', '完成探索', '2026')""", (self.cid,))
        self.assertTrue(all(not s["progress"] for s in self.sites().values()))
        with patch.dict(rules.EXPLORATION_SITES["lamp-shoal"], minimum_level=2):
            site = self.sites()["lamp-shoal"]
            self.assertFalse(site["available"])
            self.assertIn("2 级", site["reason"])
            self.act("adventure.start", site_id="lamp-shoal", kind="explore",
                     preview_version=site["preview_version"], error="ACTION_NOT_ALLOWED")
        self.act("adventure.start", kind="explore", site_id="camp", preview_version="unknown",
                 error="CONTENT_NOT_FOUND")
        self.assertIsNone(self.snapshot()["adventure"]["run"])

    def test_route_via_totals_changed_price_and_guaranteed_return(self):
        route = next(r for r in self.get("travel")["routes"] if r["destination_id"] == "tower")
        self.assertEqual((route["travel_minutes"], route["via"][0]["id"]), (90, "river"))
        self.assertTrue(route["free_return"])
        with patch.dict(rules.TRAVEL_RULES, cost_copper=4):
            tower = next(r for r in self.get("travel")["routes"] if r["destination_id"] == "tower")
            self.assertEqual(tower["cost_copper"], 8)
            self.act("travel.move", destination_id="tower", travel_version=route["travel_version"],
                     error="TRAVEL_ROUTE_CHANGED")
            self.act("travel.move", destination_id="tower", travel_version=tower["travel_version"],
                     error="ACTION_NOT_ALLOWED")
        self.travel("river")
        with patch.dict(rules.TRAVEL_RULES, cost_copper=9):
            self.assertEqual(self.travel("camp")["cost_copper"], 0)
        self.assertEqual(self.snapshot()["currency"]["copper_total"], 0)

    def test_changed_definition_requires_confirmation_and_frozen_rewards_survive(self):
        self.travel("river")
        site = self.sites()["lamp-shoal"]
        with patch.dict(rules.EXPLORATION_SITES["lamp-shoal"], step=20):
            self.act("adventure.start", site_id="lamp-shoal", kind="explore",
                     preview_version=site["preview_version"], error="SITE_CHANGED")
            run = self.explore_site("lamp-shoal", resolve=False)
        self.now = run["due_at"] / 1000
        self.assertEqual(self.act("adventure.resolve", **self.run_keys(run))["site_progress"]["after"], 20)

    def test_read_only_site_catalog_is_scoped(self):
        self.assertEqual(self.client.get(self.url + "sites?location_id=river").status_code, 422)
        self.assertEqual(self.app.test_client().get(self.url + "sites").status_code, 401)
        self.assertEqual(list(self.sites()), ["camp"])
        with self.db() as db:
            self.assertFalse(db.execute("SELECT * FROM game_states").fetchall())
            self.assertFalse(db.execute("SELECT * FROM site_progress").fetchall())
