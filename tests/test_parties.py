"""Party lifecycle, authorization, idempotency, and concurrency coverage."""

from __future__ import annotations

import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import main
from party_service import execute_party_action
from tests.test_game_actions import valid_payload


class PartyTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.old_database = main.app.config["DATABASE"]
        main.app.config.update(TESTING=True, DATABASE=str(Path(directory.name) / "party.sqlite3"))
        self.addCleanup(self._restore_config)
        main.init_db()
        self.clients = []
        self.characters = []
        self.add_player("party_owner")

    def _restore_config(self):
        main.app.config["DATABASE"] = self.old_database

    def add_player(self, username: str):
        client = main.app.test_client()
        registered = client.post("/api/v1/auth/register", json={
            "username": username, "password": "test-pass",
        })
        self.assertEqual(registered.status_code, 201, registered.json)
        character_response = client.post("/api/v1/characters", json=valid_payload())
        self.assertEqual(character_response.status_code, 201, character_response.json)
        player = {
            "client": client,
            "owner_id": registered.json["user"]["id"],
            "character": character_response.json["character"],
            "url": f"/api/v1/game/{character_response.json['character']['id']}",
        }
        self.clients.append(client)
        self.characters.append(player)
        return player

    def rows(self, sql, parameters=()):
        with closing(main.connect_db()) as connection:
            return [tuple(row) for row in connection.execute(sql, parameters)]

    def view(self, player):
        response = player["client"].get(player["url"] + "/party")
        self.assertEqual(response.status_code, 200, response.json)
        self.assertTrue(response.cache_control.no_store)
        return response.json

    def action(self, player, name, version, payload, key):
        token = player["client"].get(player["url"] + "/state").json["csrf_token"]
        return player["client"].post(
            player["url"] + "/party/actions",
            json={"action": name, "expected_party_version": version, "payload": payload},
            headers={"X-CSRF-Token": token, "Idempotency-Key": key},
        )

    def create_party(self, player=None):
        player = player or self.characters[0]
        response = self.action(player, "party.create", 0, {}, "create-party")
        self.assertEqual(response.status_code, 200, response.json)
        return response.json["result"]["party_id"]

    def invite(self, captain, target, key=None):
        party = self.view(captain)["party"]
        return self.action(
            captain, "party.invite", party["version"],
            {"target_character_id": target["character"]["id"]},
            key or "invite-" + target["character"]["id"],
        )

    def accept_invite(self, target, request_id):
        pending = next(item for item in self.view(target)["requests"] if item["id"] == request_id)
        return self.action(target, "party.request.accept", pending["party_version"],
                           {"request_id": request_id}, "accept-" + request_id)

    def test_create_requires_owner_csrf_and_idempotency(self):
        captain = self.characters[0]
        token = captain["client"].get(captain["url"] + "/state").json["csrf_token"]
        path = captain["url"] + "/party/actions"
        body = {"action": "party.create", "expected_party_version": 0, "payload": {}}
        no_csrf = captain["client"].post(path, json=body, headers={"Idempotency-Key": "csrf"})
        self.assertEqual(no_csrf.status_code, 403)
        first = captain["client"].post(path, json=body, headers={
            "X-CSRF-Token": token, "Idempotency-Key": "party-create-replay",
        })
        replay = captain["client"].post(path, json=body, headers={
            "X-CSRF-Token": token, "Idempotency-Key": "party-create-replay",
        })
        self.assertEqual(first.status_code, 200, first.json)
        self.assertEqual(replay.json, first.json)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM parties"), [(1,)])
        conflict = captain["client"].post(path, json={
            "action": "party.create", "expected_party_version": 1, "payload": {},
        }, headers={"X-CSRF-Token": token, "Idempotency-Key": "party-create-replay"})
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json["error"]["code"], "IDEMPOTENCY_KEY_REUSED")
        other = main.app.test_client()
        self.assertEqual(other.get(captain["url"] + "/party").status_code, 401)
        other.post("/api/v1/auth/register", json={"username": "party_other", "password": "test-pass"})
        self.assertEqual(other.get(captain["url"] + "/party").status_code, 404)
        other_character = other.post("/api/v1/characters", json=valid_payload()).json["character"]
        other_url = f"/api/v1/game/{other_character['id']}"
        other_token = other.get(other_url + "/state").json["csrf_token"]
        unauthorized_write = other.post(captain["url"] + "/party/actions", json=body, headers={
            "X-CSRF-Token": other_token, "Idempotency-Key": "foreign-owner-action",
        })
        self.assertEqual(unauthorized_write.status_code, 404)
        self.assertEqual(unauthorized_write.json["error"]["code"], "CHARACTER_NOT_FOUND")

    def test_invitation_acceptance_and_captain_permissions(self):
        captain = self.characters[0]
        member = self.add_player("party_member")
        party_id = self.create_party(captain)
        invite_body = {"target_character_id": member["character"]["id"]}
        invite = self.action(captain, "party.invite", self.view(captain)["party"]["version"], invite_body, "invite-replay")
        replay = self.action(captain, "party.invite", 1, invite_body, "invite-replay")
        self.assertEqual(replay.json, invite.json)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM party_requests WHERE party_id=?", (party_id,)), [(1,)])
        self.assertEqual(invite.status_code, 200, invite.json)
        self.assertEqual(invite.json["result"]["status"], "pending")
        pending = self.view(member)["requests"]
        self.assertEqual((pending[0]["type"], pending[0]["party_id"]), ("invitation", party_id))
        accepted = self.accept_invite(member, pending[0]["id"])
        self.assertEqual(accepted.status_code, 200, accepted.json)
        self.assertEqual(accepted.json["result"]["member_count"], 2)
        self.assertEqual([item["role"] for item in self.view(captain)["party"]["members"]], ["captain", "member"])
        denied = self.invite(member, self.add_player("party_third"))
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(denied.json["error"]["code"], "PARTY_PERMISSION_DENIED")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM party_members"), [(2,)])

    def test_party_lookup_is_owner_scoped_read_only_and_exposes_only_preview_fields(self):
        captain = self.characters[0]
        reader = self.add_player("party_preview_reader")
        party_id = self.create_party(captain)
        before = self.rows("SELECT id, version FROM parties"), self.rows("SELECT COUNT(*) FROM party_events")
        preview = reader["client"].get(reader["url"] + f"/party/lookup/{party_id}")
        self.assertEqual(preview.status_code, 200, preview.json)
        self.assertTrue(preview.cache_control.no_store)
        self.assertEqual(preview.json["party"], {
            "id": party_id,
            "version": 1,
            "captain_name": captain["character"]["name"],
            "member_count": 1,
            "member_limit": 4,
            "joining_locked": False,
        })
        self.assertEqual((self.rows("SELECT id, version FROM parties"), self.rows("SELECT COUNT(*) FROM party_events")), before)
        self.assertNotIn("members", preview.json["party"])
        self.assertEqual(reader["client"].get(reader["url"] + "/party/lookup/missing-party").status_code, 404)

    def test_applications_can_be_accepted_or_rejected_and_duplicate_pending_is_blocked(self):
        captain = self.characters[0]
        first = self.add_player("party_applicant_one")
        second = self.add_player("party_applicant_two")
        self.create_party(captain)
        captain_version = self.view(captain)["party"]["version"]
        apply = self.action(first, "party.apply", captain_version, {"party_id": self.view(captain)["party"]["id"]}, "apply-one")
        self.assertEqual(apply.status_code, 200, apply.json)
        captain_view = self.view(captain)
        application = next(item for item in captain_view["requests"] if item["type"] == "application")
        duplicate = self.action(first, "party.apply", application["party_version"],
                                {"party_id": application["party_id"]}, "apply-one-duplicate")
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(duplicate.json["error"]["code"], "PARTY_REQUEST_PENDING")
        rejected = self.action(captain, "party.request.reject", application["party_version"],
                               {"request_id": application["id"]}, "reject-one")
        self.assertEqual(rejected.status_code, 200, rejected.json)
        self.assertEqual(self.rows("SELECT status FROM party_requests WHERE id=?", (application["id"],)), [("rejected",)])

        party = self.view(captain)["party"]
        apply_second = self.action(second, "party.apply", party["version"], {"party_id": party["id"]}, "apply-two")
        self.assertEqual(apply_second.status_code, 200, apply_second.json)
        application = next(item for item in self.view(captain)["requests"] if item["requester_character_id"] == second["character"]["id"])
        accepted = self.action(captain, "party.request.accept", application["party_version"],
                               {"request_id": application["id"]}, "accept-application")
        self.assertEqual(accepted.status_code, 200, accepted.json)
        self.assertEqual(self.view(captain)["party"]["member_count"], 2)

    def test_four_member_limit_and_database_trigger(self):
        captain = self.characters[0]
        party_id = self.create_party(captain)
        invitees = [self.add_player(f"party_limit_{index}") for index in range(1, 5)]
        requests = []
        for invitee in invitees[:3]:
            invitation = self.invite(captain, invitee)
            self.assertEqual(invitation.status_code, 200, invitation.json)
            requests.append((invitee, invitation.json["result"]["request_id"]))
        for invitee, request_id in requests:
            accepted = self.accept_invite(invitee, request_id)
            self.assertEqual(accepted.status_code, 200, accepted.json)
        self.assertEqual(self.view(captain)["party"]["member_count"], 4)
        full = self.invite(captain, invitees[3])
        self.assertEqual(full.status_code, 409)
        self.assertEqual(full.json["error"]["code"], "PARTY_FULL")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM party_members WHERE party_id=?", (party_id,)), [(4,)])
        with closing(main.connect_db()) as connection:
            with self.assertRaisesRegex(Exception, "party is inactive or full"):
                connection.execute("""
                    INSERT INTO party_members (party_id, character_id, role, joined_at)
                    VALUES (?, ?, 'member', 'direct-insert')
                """, (party_id, invitees[3]["character"]["id"]))

    def test_member_leaves_and_captain_departure_dissolves_party(self):
        captain = self.characters[0]
        member = self.add_player("party_departing_member")
        pending_invitee = self.add_player("party_pending_cancelled")
        party_id = self.create_party(captain)
        invite = self.invite(captain, member)
        self.assertEqual(self.accept_invite(member, invite.json["result"]["request_id"]).status_code, 200)
        pending_invite = self.invite(captain, pending_invitee)
        member_party = self.view(member)["party"]
        left = self.action(member, "party.leave", member_party["version"], {}, "member-leaves")
        self.assertEqual(left.status_code, 200, left.json)
        self.assertIsNone(self.view(member)["party"])
        self.assertEqual(self.view(captain)["party"]["member_count"], 1)
        captain_party = self.view(captain)["party"]
        dissolved = self.action(captain, "party.leave", captain_party["version"], {}, "captain-leaves")
        self.assertEqual(dissolved.status_code, 200, dissolved.json)
        self.assertEqual(dissolved.json["result"]["status"], "dissolved")
        self.assertIsNone(self.view(captain)["party"])
        self.assertEqual(self.rows("SELECT status FROM parties WHERE id=?", (party_id,)), [("dissolved",)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM party_members WHERE party_id=?", (party_id,)), [(0,)])
        self.assertEqual(self.rows("SELECT status FROM party_requests WHERE id=?", (pending_invite.json["result"]["request_id"],)), [("cancelled",)])

    def test_request_rejection_is_scoped_to_invited_character(self):
        captain = self.characters[0]
        invitee = self.add_player("party_decline")
        stranger = self.add_player("party_stranger")
        self.create_party(captain)
        invite = self.invite(captain, invitee)
        request_id = invite.json["result"]["request_id"]
        stranger_version = self.view(captain)["party"]["version"]
        denied = self.action(stranger, "party.request.reject", stranger_version,
                             {"request_id": request_id}, "wrong-person-reject")
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(denied.json["error"]["code"], "PARTY_PERMISSION_DENIED")
        current = self.view(invitee)["requests"][0]
        rejected = self.action(invitee, "party.request.reject", current["party_version"],
                               {"request_id": request_id}, "invite-decline")
        self.assertEqual(rejected.status_code, 200, rejected.json)
        self.assertEqual(self.rows("SELECT status FROM party_requests WHERE id=?", (request_id,)), [("rejected",)])

    def test_simultaneous_accepts_are_serialized_and_versions_prevent_stale_membership(self):
        captain = self.characters[0]
        first = self.add_player("party_race_one")
        second = self.add_player("party_race_two")
        self.create_party(captain)
        one = self.invite(captain, first)
        two = self.invite(captain, second)
        first_request = next(item for item in self.view(first)["requests"] if item["id"] == one.json["result"]["request_id"])
        second_request = next(item for item in self.view(second)["requests"] if item["id"] == two.json["result"]["request_id"])
        version = self.view(captain)["party"]["version"]
        body_one = {"action": "party.request.accept", "expected_party_version": version,
                    "payload": {"request_id": first_request["id"]}}
        body_two = {"action": "party.request.accept", "expected_party_version": version,
                    "payload": {"request_id": second_request["id"]}}
        barrier = threading.Barrier(2)

        def attempt(player, body, key):
            with closing(main.connect_db()) as connection:
                barrier.wait(timeout=5)
                try:
                    result = execute_party_action(connection, player["character"]["id"],
                                                  player["owner_id"], body, key)
                    return ("ok", result)
                except Exception as error:
                    return ("error", getattr(error, "code", type(error).__name__))

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(
                lambda args: attempt(*args),
                ((first, body_one, "race-one"), (second, body_two, "race-two")),
            ))
        self.assertEqual(sum(result[0] == "ok" for result in results), 1)
        self.assertEqual(sum(result == ("error", "PARTY_VERSION_CONFLICT") for result in results), 1)
        self.assertEqual(self.view(captain)["party"]["member_count"], 2)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM party_members"), [(2,)])


if __name__ == "__main__":
    unittest.main()
