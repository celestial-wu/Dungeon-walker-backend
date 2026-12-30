"""System board visibility, paging and read-only API checks."""

import os
import tempfile
import unittest
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import game_catalog as catalog
from board_service import board_page
from game_errors import GameActionError
from tests.board_fixture import BOARD_NOTICES

with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, DUNGEON_DB_PATH=str(Path(tmp) / "import.db")):
    import main
    from tests.test_game_actions import valid_payload


def notice_ids(page):
    return [notice["notice_id"] for notice in page["notices"]]


class BoardRulesTest(unittest.TestCase):
    def test_server_time_includes_publication_and_excludes_expiry(self):
        start = datetime(2026, 1, 2, tzinfo=timezone.utc)
        end = start + timedelta(hours=1)
        tick = timedelta(microseconds=1)
        local = dict(BOARD_NOTICES["camp-watch"], expires_at="2026-01-02T01:00:00Z")
        with patch.dict(catalog.BOARD_NOTICES, {"window": local, "global": BOARD_NOTICES["trail-guide"]}, clear=True):
            for instant in (start - tick, end, end + tick):
                self.assertEqual(notice_ids(board_page("camp", None, 20, now=instant)), ["global"])
            for instant in (start, end - tick):
                page = board_page("camp", None, 1, now=instant)
                self.assertEqual(notice_ids(page), ["window"])
                self.assertEqual(page["next_cursor"], "window")
            with self.assertRaises(GameActionError) as failure:
                board_page("camp", "window", 1, now=end)
            self.assertEqual(failure.exception.status, 422)

    def test_invalid_entries_omitted_without_broadening_scope(self):
        sample = BOARD_NOTICES["trail-guide"]
        entries = {
            "valid": sample,
            "missing": {key: value for key, value in sample.items() if key != "location_id"},
            "unknown": dict(sample, location_id="castle"),
            "malformed": dict(sample, location_id=[]),
            "bad id": sample,
            "blank": dict(sample, title=" "),
            "long": dict(sample, body="长" * 4001),
            "extra": dict(sample, private="internal"),
            "date": dict(sample, published_at="2026-02-30T00:00:00Z"),
            "naive": dict(sample, published_at="2026-01-01T00:00:00"),
            "empty-window": dict(sample, expires_at=sample["published_at"]),
            "reversed": dict(sample, expires_at="2025-01-01T00:00:00Z"),
        }
        with patch.dict(catalog.BOARD_NOTICES, entries, clear=True), self.assertLogs("board_service", "ERROR") as logs:
            page = board_page("camp", None, 20, now=datetime(2026, 2, 1, tzinfo=timezone.utc))
        self.assertEqual(page, {"notices": [{"notice_id": "valid", **sample}], "next_cursor": None})
        self.assertEqual(len(logs.records), len(entries) - 1)


class BoardApiTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for context in (
            patch.dict(main.app.config, TESTING=True, DATABASE=str(Path(directory.name) / "board.db")),
            patch.dict(catalog.BOARD_NOTICES, deepcopy(BOARD_NOTICES), clear=True),
        ):
            context.start()
            self.addCleanup(context.stop)
        clock = patch("board_service.datetime", wraps=datetime)
        clock.start().now.return_value = datetime(2026, 2, 1, tzinfo=timezone.utc)
        self.addCleanup(clock.stop)
        main.init_db()
        self.client = main.app.test_client()
        account = {"username": "board_user", "password": "test-pass"}
        self.assertEqual(self.client.post("/api/v1/auth/register", json=account).status_code, 201)
        cid = self.client.post("/api/v1/characters", json=valid_payload()).json["character"]["id"]
        self.url = "/api/v1/game/" + cid

    def get(self, query=""):
        response = self.client.get(self.url + "/board" + query)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertTrue(response.cache_control.no_store)
        return response.json

    def snapshot(self):
        with closing(main.connect_db()) as conn:
            return {table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")]
                    for table in ("game_states", "character_wallets", "game_logs", "game_action_requests", "mail_messages")}

    def test_only_owner_can_read_and_empty_catalog_has_no_example_data(self):
        other = main.app.test_client()
        path = self.url + "/board"
        self.assertEqual(other.get(path).status_code, 401)
        other.post("/api/v1/auth/register", json={"username": "visitor", "password": "test-pass"})
        self.assertEqual(other.get(path).status_code, 404)
        self.assertEqual(self.client.get("/api/v1/game/absent/board").status_code, 404)
        catalog.BOARD_NOTICES.clear()
        self.assertEqual(self.get(), {"state_version": 1, "notices": [], "next_cursor": None})

    def test_initial_preview_does_not_initialize_character_or_mail(self):
        with patch.dict(catalog.INITIAL_MAIL, {"welcome": {"title": "信", "body": "消息"}}):
            page = self.get()
            self.assertEqual(page["state_version"], 1)
            self.assertEqual(notice_ids(page), ["camp-watch", "trail-guide"])
            self.assertEqual(page["notices"][0], {"notice_id": "camp-watch", **BOARD_NOTICES["camp-watch"]})
            self.assertEqual(self.get(), page)
            self.assertFalse(any(self.snapshot().values()))

    def test_travel_changes_visibility_and_rejects_old_local_cursor(self):
        cursor = self.get("?limit=1")["next_cursor"]
        token = self.client.get(self.url + "/state").json["csrf_token"]
        action = {"action": "travel.move", "expected_state_version": 1, "payload": {"destination_id": "river"}}
        response = self.client.post(self.url + "/actions", json=action,
                                    headers={"X-CSRF-Token": token, "Idempotency-Key": "travel"})
        self.assertEqual(response.status_code, 200, response.json)
        snapshot = self.snapshot()
        page = self.get()
        self.assertEqual(page["state_version"], 2)
        self.assertEqual(notice_ids(page), ["river-crossing", "trail-guide"])
        self.assertEqual(self.client.get(self.url + "/board?before=" + cursor).status_code, 422)
        self.assertEqual(self.snapshot(), snapshot)

    def test_paging_tie_breaks_and_newer_or_removed_notices(self):
        entries = catalog.BOARD_NOTICES
        for i in range(20):
            entries[f"note-{i:02}"] = dict(entries["camp-watch"])
        first = self.get()
        self.assertEqual(notice_ids(first), [f"note-{i:02}" for i in reversed(range(20))])
        self.assertEqual(first["next_cursor"], "note-00")
        entries["new"] = dict(entries["camp-watch"], published_at="2026-01-31T00:00:00Z")
        query = "?before=" + first["next_cursor"]
        last = self.get(query)
        self.assertEqual(notice_ids(last), ["camp-watch", "trail-guide"])
        self.assertIsNone(last["next_cursor"])
        self.assertEqual(len(self.get("?limit=100")["notices"]), 23)
        del entries["note-00"]
        self.assertEqual(self.client.get(self.url + "/board" + query).status_code, 422)

    def test_rejects_client_scope_clock_unknown_and_duplicate_parameters(self):
        for query in ("limit=0", "limit=101", "limit=-1", "limit=1.0", "limit=1&limit=2",
                      "before=", "before=missing", "before=river-crossing", "before=" + "x" * 129,
                      "before=camp-watch&before=camp-watch", "location_id=river", "now=2100", "body=test"):
            with self.subTest(query=query):
                response = self.client.get(self.url + "/board?" + query)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json["error"]["code"], "VALIDATION_FAILED")

    def test_no_player_writes_or_game_action_side_effects(self):
        token = self.client.get(self.url + "/state").json["csrf_token"]
        snapshot = self.snapshot()
        self.assertEqual(self.client.post(self.url + "/board", json={"body": "test"}).status_code, 405)
        for action in ("board.post", "board.reply", "board.delete"):
            response = self.client.post(self.url + "/actions", json={
                "action": action, "expected_state_version": 1, "payload": {"body": "test"},
            }, headers={"X-CSRF-Token": token, "Idempotency-Key": action})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json["error"]["code"], "ACTION_NOT_ALLOWED")
        self.assertEqual(self.snapshot(), snapshot)
