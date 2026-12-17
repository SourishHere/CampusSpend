import os
import tempfile
import unittest
from pathlib import Path

_tmp = tempfile.TemporaryDirectory()
os.environ["SANTASORTED_DB"] = str(Path(_tmp.name) / "test.db")
os.environ["FLASK_SECRET_KEY"] = "test-secret-key"
import app as santa


class SecretSantaTests(unittest.TestCase):
    def setUp(self):
        self.client = santa.app.test_client()
        with santa.conn() as c:
            c.execute("DELETE FROM assignments")
            c.execute("DELETE FROM participants")
            c.execute("DELETE FROM events")
        created = self.client.post("/api/events", json={
            "name": "Test Exchange", "host": "Organizer", "budget": 500
        })
        self.assertEqual(created.status_code, 201)
        self.event = created.get_json()
        self.eid = self.event["id"]

    def test_private_one_time_draw(self):
        clients = {}
        for name in ("Ava", "Ben", "Chris", "Dee"):
            client = santa.app.test_client()
            response = client.post(f"/api/events/{self.eid}/join", json={
                "name": name, "pin": "private-passphrase"
            })
            self.assertEqual(response.status_code, 201)
            clients[name] = client

        draw = self.client.post(f"/api/events/{self.eid}/draw")
        self.assertEqual(draw.status_code, 200)
        self.assertEqual(self.client.post(f"/api/events/{self.eid}/draw").status_code, 409)

        recipients = set()
        for name, client in clients.items():
            me = client.get(f"/api/events/{self.eid}/me").get_json()
            self.assertTrue(me["drawn"])
            recipient = me["recipient"]["name"]
            self.assertNotEqual(name, recipient)
            recipients.add(recipient)
        self.assertEqual(len(recipients), 4)

    def test_organiser_access_key_and_lock(self):
        key = self.event["host_token"]
        other = santa.app.test_client()
        self.assertEqual(other.post(f"/api/events/{self.eid}/host-login",
                                    json={"token": "wrong"}).status_code, 403)
        self.assertEqual(other.post(f"/api/events/{self.eid}/host-login",
                                    json={"token": key}).status_code, 200)

    def test_participant_cannot_join_after_draw(self):
        for name in ("Ava", "Ben", "Chris"):
            self.client.post(f"/api/events/{self.eid}/join", json={
                "name": name, "pin": "private-passphrase"
            })
        self.assertEqual(self.client.post(f"/api/events/{self.eid}/draw").status_code, 200)
        late = santa.app.test_client().post(f"/api/events/{self.eid}/join", json={
            "name": "Late", "pin": "private-passphrase"
        })
        self.assertEqual(late.status_code, 409)


if __name__ == "__main__":
    unittest.main()
