"""D01. Log windows and local guidance must agree with the action catalogs."""

from unittest.mock import patch

import game_catalog as rules
from tests.adventure_case import AdventureCase
from tests.economy_fixture import SHOP_OFFERS


class LocationGuideTest(AdventureCase):
    def test_log_windows_use_ids_with_gaps_and_independent_cursors(self):
        _, other = self.new_player()

        def insert(start, end):
            with self.db() as db, db:
                for number in range(start, end + 1):
                    for cid in (self.cid, other):
                        db.execute("""INSERT INTO game_logs (character_id, event_id, event_type, message, created_at)
                                    VALUES (?, ?, 'system', ?, '2027-01-01T00:00:00Z')""",
                                   (cid, f"{cid}:{number}", str(number) if cid == self.cid else "private"))

        def messages(page):
            return [int(row["message"]) for row in page["logs"]]

        insert(1, 105)
        newest = self.get("state?log_latest=1&log_limit=100&include_inventory=0")
        self.assertEqual(messages(newest), list(range(6, 106)))
        self.assertNotIn("inventory", newest["state"])
        self.assertEqual(self.get("state?log_after=0")["logs"][-1]["message"], "100")
        insert(106, 207)
        older = self.get("state?log_before=" + str(newest["previous_log_cursor"]))
        self.assertEqual(messages(older), [1, 2, 3, 4, 5])
        self.assertIsNone(older["previous_log_cursor"])
        later = self.get("state?log_after=" + str(newest["next_log_cursor"]))
        self.assertTrue(later["has_newer_logs"])
        rest = self.get("state?log_after=" + str(later["next_log_cursor"]))
        self.assertEqual(messages(later) + messages(rest), list(range(106, 208)))
        self.assertFalse(rest["has_newer_logs"])
        self.assertEqual(self.client.get(self.url + "state?log_before=2").status_code, 422)

    def test_invalid_cursors_and_empty_page(self):
        self.assertEqual(self.get("state?log_latest=1")["next_log_cursor"], 0)
        for query in ("log_latest=0", "log_before=0", "log_after=1&log_latest=1", "log_limit=101",
                      "log_after=0&log_after=0", "log_before=-1", "log_after=9223372036854775808"):
            with self.subTest(query=query):
                self.assertEqual(self.client.get(self.url + "state?" + query).status_code, 422)

    def test_location_changes_service_and_notice(self):
        home = self.snapshot()["guide"]
        self.assertEqual(home["notice"]["notice_id"], "camp-guide")
        self.assertEqual(home["services"]["rest"]["status"], "open")
        self.travel("river")
        river = self.snapshot()["guide"]
        self.assertEqual(river["services"]["rest"], {"status": "elsewhere", "locations": ["camp"]})
        self.assertEqual(river["return_route"]["cost_copper"], 0)
        self.assertEqual(river["notice"]["notice_id"], "river-trail")
        with patch.dict(rules.BOARD_NOTICES["river-trail"], expires_at="2026-12-02T00:00:00Z"):
            self.assertIsNone(self.snapshot()["guide"]["notice"])

    def test_service_distinguishes_empty_unavailable_restricted_and_sold_out(self):
        def status():
            return self.snapshot()["guide"]["services"]["shop"]["status"]
        with patch.dict(rules.SHOP_OFFERS, clear=True):
            self.assertEqual(status(), "closed")
            rules.SHOP_OFFERS["test"] = offer = dict(SHOP_OFFERS["scrap"], minimum_level=2)
            self.assertEqual(status(), "locked")
            self.assertEqual(self.get("economy")["offers"], [])
            offer.update(minimum_level=1, class_ids={"wizard"})
            self.assertEqual(status(), "locked")
            offer.update(class_ids={"fighter"}, stock=0)
            self.assertEqual(status(), "sold_out")
            offer.update(stock=1)
            self.assertEqual(status(), "open")
            offer.update(location_ids={"river"})
            self.assertEqual(status(), "elsewhere")
            offer.update(price_copper=-1)
            self.assertEqual(status(), "error")
