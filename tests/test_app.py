import os
import tempfile
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_tmp = tempfile.TemporaryDirectory()
os.environ["SANTASORTED_DB"] = str(Path(_tmp.name) / "secret-santa-tests.db")
os.environ["FLASK_SECRET_KEY"] = "test-only-secret-key"
import app as santa


class SecretSantaTests(unittest.TestCase):
    def setUp(self):
        self.client = santa.app.test_client()
        with santa.conn() as db:
            db.execute("DELETE FROM assignments")
            db.execute("DELETE FROM participants")
            db.execute("DELETE FROM events")
        response = self.client.post("/api/events", json={
            "name": "Test Exchange",
            "host": "Organizer",
            "budget": 500,
        })
        self.assertEqual(response.status_code, 201)
        self.event = response.get_json()
        self.eid = self.event["id"]

    def test_database_writes_persist(self):
        guest = santa.app.test_client()
        response = guest.get(f"/api/events/{self.eid}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["name"], "Test Exchange")

    def test_private_one_time_draw_has_no_self_assignments(self):
        participants = {}
        for name in ("Ava", "Ben", "Chris", "Dee"):
            client = santa.app.test_client()
            joined = client.post(f"/api/events/{self.eid}/join", json={
                "name": name, "pin": "private-passphrase"
            })
            self.assertEqual(joined.status_code, 201)
            client.put(f"/api/events/{self.eid}/wishlist", json={
                "wishlist": f"Gift ideas for {name}"
            })
            participants[name] = client

        self.assertEqual(self.client.post(f"/api/events/{self.eid}/draw").status_code, 200)
        recipients = set()
        for giver, client in participants.items():
            response = client.get(f"/api/events/{self.eid}/me")
            self.assertEqual(response.status_code, 200)
            recipient = response.get_json()["recipient"]["name"]
            self.assertNotEqual(giver, recipient)
            recipients.add(recipient)
        self.assertEqual(len(recipients), len(participants))
        self.assertEqual(self.client.post(f"/api/events/{self.eid}/draw").status_code, 409)

    def test_organiser_can_reauthenticate_with_access_key(self):
        fresh = santa.app.test_client()
        self.assertFalse(fresh.get(f"/api/events/{self.eid}").get_json()["host"])
        wrong = fresh.post(f"/api/events/{self.eid}/host-login", json={"token": "wrong"})
        self.assertEqual(wrong.status_code, 403)
        login = fresh.post(f"/api/events/{self.eid}/host-login", json={
            "token": self.event["host_token"]
        })
        self.assertEqual(login.status_code, 200)
        self.assertTrue(fresh.get(f"/api/events/{self.eid}").get_json()["host"])

    def test_join_is_closed_after_draw(self):
        for name in ("Ava", "Ben", "Chris"):
            self.assertEqual(santa.app.test_client().post(
                f"/api/events/{self.eid}/join",
                json={"name": name, "pin": "private-passphrase"}
            ).status_code, 201)
        self.assertEqual(self.client.post(f"/api/events/{self.eid}/draw").status_code, 200)
        late = santa.app.test_client().post(f"/api/events/{self.eid}/join", json={
            "name": "Late", "pin": "private-passphrase"
        })
        self.assertEqual(late.status_code, 409)


if __name__ == "__main__":
    unittest.main()
