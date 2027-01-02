"""D02. Real, zero-asset adventure routes without any demo catalog injection."""

from unittest.mock import patch

import game_catalog as catalog
from tests.adventure_case import AdventureCase


class FirstAdventureTest(AdventureCase):
    def start(self, success):
        state = self.snapshot()
        self.assertEqual((state["currency"]["copper_total"], state["inventory"]), (0, []))
        quest = next(q for q in self.get("quests")["quests"] if q["quest_id"] == "river-lantern")
        self.act("quest.accept", quest_id=quest["quest_id"], quest_version=quest["quest_version"], replay=True)
        activity = self.get("economy")["activities"][0]
        self.assertEqual(activity["success_percent"], 60)
        self.app.config["GAME_RANDOM_SOURCE"] = lambda: 0.4 if success else 0.39
        result = self.act("income.start", activity_id=activity["id"],
                          activity_version=activity["activity_version"], replay=True)
        self.assertEqual((result["success"], result["reward_copper"]), (success, 6 if success else 0))

    def buy(self, error=None):
        offer = next(o for o in self.get("economy")["offers"] if o["id"] == "buy-gauze")
        return self.act("shop.buy", offer_id=offer["id"], offer_version=offer["offer_version"],
                        quantity=1, error=error, replay=True)

    def gather(self, extra=0):
        self.travel("river")
        for number, roll in enumerate([0.25, 0.75] + [0.25] * extra, start=1):
            self.app.config["GAME_RANDOM_SOURCE"] = lambda: roll
            self.act("exploration.start", location_id="river", replay=True)
            self.assertEqual(self.stack("blue-reed")["quantity"], number)
        quest = self.snapshot()["guide"]["quests"][0]
        self.assertEqual((quest["status"], quest["objectives"][0]["progress"]), ("complete", 2))
        self.travel("camp")

    def recipe(self, name="wrap"):
        return next(r for r in self.get("economy")["recipes"] if r["id"] == name)

    def craft(self, name="wrap"):
        return self.act("craft.start", recipe_id=name, recipe_version=self.recipe(name)["recipe_version"], replay=True)

    def claim(self):
        self.act("quest.claim", quest_id="river-lantern", replay=True)
        self.act("quest.claim", quest_id="river-lantern", error="ACTION_NOT_ALLOWED")

    def finish(self, ledger):
        self.craft()
        item = self.stack("reed-wrap")
        self.assertEqual(item["use"]["heal_hp"], 3)
        self.act("inventory.use", stack_id=item["id"], quantity=1, replay=True)
        self.act("rest.start", kind="long")
        state = self.snapshot()
        self.assertEqual(state["inventory"], [])
        self.assertEqual((state["hp"]["current"], state["injuries"], state["character"]["experience_points"]),
                         (12, 0, 30))
        self.assertEqual(state["currency"]["copper_total"], sum(ledger))
        self.assertEqual([r["delta_copper"] for r in reversed(self.get("currency-ledger")["entries"])], ledger)

    def test_success_from_new_character_without_mail(self):
        self.start(True)
        self.buy()
        self.gather()
        self.claim()
        self.finish([6, -2, 10, -2])
        page = self.get("mail")
        self.assertEqual(page["unread_count"], 1)
        self.assertFalse(page["messages"][0]["items"])

    def test_failed_work_does_not_block_existing_empty_character(self):
        with patch.dict(catalog.INITIAL_MAIL, clear=True), patch.dict(catalog.QUEST_DEFINITIONS, clear=True):
            self.assertEqual(self.get()["state"]["inventory"], [])
            self.assertEqual(self.get("quests")["quests"], [])
        self.start(False)
        self.buy("INSUFFICIENT_FUNDS")
        self.gather()
        self.claim()
        self.buy()
        self.finish([10, -2, -2])
        self.assertEqual(self.get("mail")["messages"], [])

    @patch.dict(catalog.SHOP_OFFERS["buy-gauze"], stock=0)
    def test_stock_exhausted_renewable_gauze_and_free_recovery(self):
        self.start(False)
        self.buy("ACTION_NOT_ALLOWED")
        self.gather(extra=2)
        self.claim()
        self.craft("weave-gauze")
        self.assertEqual(self.stack("blue-reed")["quantity"], 2)
        self.craft()
        self.act("rest.start", kind="long")
        self.assertEqual(self.snapshot()["currency"]["copper_total"], 8)

    def test_preview_quantities_and_eligibility(self):
        self.start(True)
        self.buy()
        self.gather()
        recipe = self.recipe()
        counts = {i["item_id"]: i["available"] for i in recipe["ingredients"]}
        self.assertEqual(counts, {"blue-reed": 2, "gauze": 1})
        for change, error in (({"class_ids": {"wizard"}}, "ACTION_NOT_ALLOWED"),
                              ({"cost_copper": 3}, "CRAFT_RECIPE_CHANGED")):
            with patch.dict(catalog.CRAFT_RECIPES["wrap"], change):
                self.act("craft.start", recipe_id="wrap", recipe_version=recipe["recipe_version"], error=error)
        self.assertEqual(self.recipe(), recipe)
        self.assertEqual(self.snapshot()["currency"]["copper_total"], 4)
