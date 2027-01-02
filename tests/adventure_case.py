"""Reusable offline player for the published adventure, always on a disposable database."""

import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from app_factory import create_app
from db import connect_db

with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, DUNGEON_DB_PATH=str(Path(folder) / "setup.db")):
    from tests.test_game_actions import valid_payload


class AdventureCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = str(Path(folder.name) / "play.db")
        override = patch.dict(os.environ, DUNGEON_DB_PATH=self.database)
        override.start()
        self.addCleanup(override.stop)
        self.app = create_app()
        self.now = 1_800_000_000.0
        self.app.config.update(TESTING=True, GAME_RANDOM_SOURCE=lambda: 0.91, GAME_CLOCK=lambda: self.now)
        self.client, self.cid = self.new_player()
        self.url = f"/api/v1/game/{self.cid}/"

    def new_player(self, profile=None):
        client = self.app.test_client()
        account = {"username": "user" + uuid4().hex[:10], "password": "test-pass"}
        self.assertEqual(client.post("/api/v1/auth/register", json=account).status_code, 201)
        response = client.post("/api/v1/characters", json=profile or valid_payload())
        self.assertEqual(response.status_code, 201, response.json)
        return client, response.json["character"]["id"]

    def db(self):
        return closing(connect_db(self.app))

    def get(self, resource="state"):
        r = self.client.get(self.url + resource)
        self.assertEqual(r.status_code, 200, r.json)
        return r.json

    def snapshot(self):
        return self.get("state?include_guide=1&log_latest=1")["state"]

    def act(self, action, *, error=None, replay=False, finish=True, **payload):
        before = self.get()
        headers = {"Idempotency-Key": uuid4().hex, "X-CSRF-Token": before["csrf_token"]}
        body = {"action": action, "expected_state_version": before["state"]["version"], "payload": payload}

        def send():
            return self.client.post(self.url + "actions", json=body, headers=headers)

        result = send()
        if error:
            self.assertGreaterEqual(result.status_code, 400, result.json)
            self.assertEqual(result.json["error"]["code"], error, result.json)
            self.assertEqual(self.get()["state"], before["state"])
            return result.json["error"]
        self.assertEqual(result.status_code, 200, result.json)
        if replay:
            self.assertEqual(send().json, result.json)
        if finish and action in ("exploration.start", "income.start") and "run" in result.json["result"]:
            run = result.json["result"]["run"]
            self.now = run["due_at"] / 1000
            return self.act("adventure.resolve", replay=replay, **self.run_keys(run))
        return result.json["result"]

    @staticmethod
    def run_keys(run):
        return {k: run[k] for k in ("run_id", "round_no", "run_version")}

    def travel(self, target):
        route = next(r for r in self.get("travel")["routes"] if r["destination_id"] == target)
        return self.act("travel.move", destination_id=target, travel_version=route["travel_version"])

    def explore_site(self, target, *, rounds=1, resolve=True, **options):
        site = next(r for r in self.get("sites")["sites"] if r["site_id"] == target)
        run = self.act("adventure.start", kind="explore", site_id=target, rounds=rounds,
                       preview_version=site["preview_version"], **options)["run"]
        if not resolve:
            return run
        self.now = run["due_at"] / 1000
        return self.act("adventure.resolve", **self.run_keys(run), replay=True)

    def stack(self, item, container="inventory"):
        return next(i for i in self.get(container)[container] if i["item_id"] == item)
