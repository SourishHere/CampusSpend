import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_tmp = tempfile.TemporaryDirectory()
os.environ["SANTASORTED_DB"] = str(Path(_tmp.name) / "secret-santa-tests.db")
os.environ["FLASK_SECRET_KEY"] = "test-only-secret-key-long-enough"

import app as santa  # noqa: E402
from concierge import suggest_gifts  # noqa: E402


class SecretSantaTests(unittest.TestCase):
    def setUp(self):
        santa.app.config["TESTING"] = True
        self.host = santa.app.test_client()
        with santa.store.conn(immediate=True) as db:
            db.execute("DELETE FROM notifications")
            db.execute("DELETE FROM audit_logs")
            db.execute("DELETE FROM messages")
            db.execute("DELETE FROM assignments")
            db.execute("DELETE FROM exclusions")
            db.execute("DELETE FROM participants")
            db.execute("DELETE FROM events")
        resp = self.host.post(
            "/api/events",
            json={
                "name": "WinterHacks Multi-City Exchange",
                "host": "Sourish",
                "budget": 600,
                "currency": "₹",
                "city": "Multi-city",
                "shipping_deadline": "2026-12-23",
                "exchange_date": "2026-12-25",
                "no_mutual_swaps": True,
            },
        )
        self.assertEqual(resp.status_code, 201)
        self.event = resp.get_json()
        self.eid = self.event["id"]

    def _join(self, name, pin="winter-pass", city="Delhi"):
        c = santa.app.test_client()
        r = c.post(f"/api/events/{self.eid}/join", json={"name": name, "pin": pin, "city": city})
        self.assertEqual(r.status_code, 201, r.get_json())
        return c

    def _ids_by_name(self):
        info = self.host.get(f"/api/events/{self.eid}").get_json()
        return {p["name"]: p["id"] for p in info["participants"] if p["active"]}

    def test_event_code_format_and_missing_page(self):
        self.assertEqual(len(self.eid), 8)
        self.assertTrue(self.eid.isalnum())
        missing = santa.app.test_client().get("/join/NOPE9999")
        self.assertEqual(missing.status_code, 404)
        self.assertIn(b"NOPE9999", missing.data)
        self.assertEqual(
            santa.app.test_client().post("/api/events/NOPE9999/participant-login", json={"name": "A", "pin": "123456"}).status_code,
            404,
        )

    def test_case_insensitive_names_and_rejoin_after_removal(self):
        self._join("Alice")
        dup = santa.app.test_client().post(
            f"/api/events/{self.eid}/join",
            json={"name": "alice", "pin": "another-pass"},
        )
        self.assertEqual(dup.status_code, 409)

        alice_id = self._ids_by_name()["Alice"]
        rem = self.host.post(f"/api/events/{self.eid}/participants/{alice_id}/remove")
        self.assertEqual(rem.status_code, 200)

        # After removal, the same name can cleanly rejoin!
        self._join("Alice", pin="new-passphrase")

    def test_session_cookie_does_not_leak_raw_host_hash(self):
        ev = santa.store.get_event(self.eid)
        with self.host.session_transaction() as sess:
            marker = sess.get(f"host:{self.eid}")
        self.assertIsNotNone(marker)
        self.assertNotEqual(marker, ev["host_hash"])
        self.assertNotIn("scrypt:", str(marker))

    def test_exclusions_draw_proof_and_organiser_privacy(self):
        clients = {
            "Ava": self._join("Ava", city="Delhi"),
            "Ben": self._join("Ben", city="Mumbai"),
            "Chris": self._join("Chris", city="Bengaluru"),
            "Dee": self._join("Dee", city="Pune"),
        }
        ids = self._ids_by_name()
        r = self.host.post(
            f"/api/events/{self.eid}/exclusions",
            json={"giver_id": ids["Ava"], "receiver_id": ids["Ben"], "bidirectional": True, "reason": "Couples"},
        )
        self.assertEqual(r.status_code, 201)
        self.assertTrue(r.get_json()["feasibility"]["feasible"])

        draw = self.host.post(f"/api/events/{self.eid}/draw")
        self.assertEqual(draw.status_code, 200)
        root = draw.get_json()["draw_commitment"]

        # Organiser cannot see pairings before reveal party.
        info = self.host.get(f"/api/events/{self.eid}").get_json()
        self.assertNotIn("reveal_chain", info)

        pairings = {}
        for giver, client in clients.items():
            me = client.get(f"/api/events/{self.eid}/me").get_json()
            rec = me["recipient"]["name"]
            self.assertNotEqual(giver, rec)
            pairings[giver] = rec

            # Verify salted SHA-256 commitment matches.
            proof = me["proof"]
            computed = hashlib.sha256(
                f"{proof['event_id']}:{proof['giver_id']}:{proof['receiver_id']}:{proof['salt']}".encode()
            ).hexdigest()
            self.assertEqual(computed, proof["edge_commitment"])
            self.assertEqual(proof["draw_commitment"], root)

        self.assertNotEqual(pairings["Ava"], "Ben")
        self.assertNotEqual(pairings["Ben"], "Ava")
        for g, r_name in pairings.items():
            self.assertNotEqual(pairings[r_name], g)

    def test_zero_leak_post_draw_dropout_repair_and_late_join(self):
        clients = {n: self._join(n) for n in ("Ava", "Ben", "Chris", "Dee", "Eve")}
        self.assertEqual(self.host.post(f"/api/events/{self.eid}/draw").status_code, 200)

        before = {n: c.get(f"/api/events/{self.eid}/me").get_json()["recipient"]["name"] for n, c in clients.items()}
        dropped = "Ben"
        dropped_id = self._ids_by_name()[dropped]

        repair = self.host.post(f"/api/events/{self.eid}/participants/{dropped_id}/remove")
        self.assertEqual(repair.status_code, 200, repair.get_json())
        rdata = repair.get_json()
        self.assertEqual(rdata["mode"], "post_draw_repair")
        self.assertEqual(rdata["changed_givers_count"], 1)
        self.assertEqual(rdata["unchanged_count"], 3)
        self.assertEqual(rdata["strategy"], "direct_splice")
        # Organiser response must NOT leak which giver changed or who they got!
        self.assertNotIn("changed_givers", rdata)
        self.assertNotIn("assignments", rdata)

        after = {
            n: c.get(f"/api/events/{self.eid}/me").get_json()["recipient"]["name"]
            for n, c in clients.items()
            if n != dropped
        }
        changed_people = [n for n in after if before[n] != after[n]]
        self.assertEqual(len(changed_people), 1)
        affected = changed_people[0]
        self.assertTrue(clients[affected].get(f"/api/events/{self.eid}/me").get_json()["reassigned_notice"])
        # Dropped person's recipient is now gifted by the affected giver!
        self.assertEqual(after[affected], before[dropped])

        # Now splice in a late joiner!
        lj = self.host.post(
            f"/api/events/{self.eid}/late-join",
            json={"name": "Finn", "pin": "finn-pass", "city": "Chennai"},
        )
        self.assertEqual(lj.status_code, 201, lj.get_json())
        self.assertEqual(lj.get_json()["existing_givers_changed"], 1)

    def test_anonymous_elf_qa_isolation_and_gift_status(self):
        clients = {n: self._join(n) for n in ("Ava", "Ben", "Chris")}
        self.host.post(f"/api/events/{self.eid}/draw")

        # Find who Ava is gifting to.
        ava_rec = clients["Ava"].get(f"/api/events/{self.eid}/me").get_json()["recipient"]["name"]
        third = [n for n in clients if n not in ("Ava", ava_rec)][0]

        # Ava asks her recipient anonymously.
        sent = clients["Ava"].post(
            f"/api/events/{self.eid}/messages/to_recipient",
            json={"body": "Prefer coffee or tea?"},
        )
        self.assertEqual(sent.status_code, 201)

        # Recipient sees it under from_santa, NOT third party.
        rec_msgs = clients[ava_rec].get(f"/api/events/{self.eid}/messages/from_santa").get_json()["messages"]
        self.assertEqual(len(rec_msgs), 1)
        self.assertEqual(rec_msgs[0]["sender_role"], "santa")
        self.assertEqual(rec_msgs[0]["body"], "Prefer coffee or tea?")

        third_msgs = clients[third].get(f"/api/events/{self.eid}/messages/from_santa").get_json()["messages"]
        self.assertEqual(len(third_msgs), 0)

        # Recipient replies anonymously.
        rep = clients[ava_rec].post(
            f"/api/events/{self.eid}/messages/from_santa",
            json={"body": "Assam tea please!"},
        )
        self.assertEqual(rep.status_code, 201)
        ava_thread = clients["Ava"].get(f"/api/events/{self.eid}/messages/to_recipient").get_json()["messages"]
        self.assertEqual(len(ava_thread), 2)

        # Gift status update notifies recipient anonymously & aggregates for host.
        st = clients["Ava"].put(f"/api/events/{self.eid}/gift-status", json={"status": "shipped"})
        self.assertEqual(st.status_code, 200)
        rec_me = clients[ava_rec].get(f"/api/events/{self.eid}/me").get_json()
        self.assertEqual(rec_me["incoming_gift_status"], "shipped")
        host_info = self.host.get(f"/api/events/{self.eid}").get_json()
        self.assertEqual(host_info["gift_progress"]["shipped"], 1)

    def test_wishlist_tags_avoid_and_concierge_respects_allergies(self):
        clients = {n: self._join(n, city="Delhi" if n == "Ava" else "Bengaluru") for n in ("Ava", "Ben", "Chris")}
        clients["Ben"].put(
            f"/api/events/{self.eid}/wishlist",
            json={
                "wishlist": "I love fiction books and cozy winter stuff",
                "wishlist_tags": ["books", "cozy"],
                "avoid": "coffee, wool, chocolate",
                "wishlist_link": "https://example.com/list",
                "city": "Bengaluru",
                "shipping_note": "Hostel gate 2",
            },
        )
        self.host.post(f"/api/events/{self.eid}/draw")

        # Direct unit check on concierge allergen filtering.
        res = suggest_gifts(
            wishlist="cozy coffee chocolate book",
            tags=["books", "cozy", "snacks"],
            avoid="coffee, wool, chocolate",
            budget=600,
            currency="₹",
            cross_city=True,
        )
        titles = " ".join(x["title"].lower() for x in res["suggestions"])
        self.assertNotIn("coffee", titles)
        self.assertNotIn("chocolate", titles)
        self.assertNotIn("merino", titles)
        self.assertTrue(len(res["suggestions"]) >= 1)

        # Endpoint check for signed-in participant.
        c_resp = clients["Ava"].get(f"/api/events/{self.eid}/concierge")
        self.assertEqual(c_resp.status_code, 200)
        self.assertTrue(len(c_resp.get_json()["suggestions"]) >= 1)

    def test_reveal_party_and_santa_guesses(self):
        clients = {n: self._join(n) for n in ("Ava", "Ben", "Chris")}
        self.host.post(f"/api/events/{self.eid}/draw")
        ids = self._ids_by_name()

        # Ava guesses someone.
        g = clients["Ava"].post(f"/api/events/{self.eid}/guess-santa", json={"santa_id": ids["Ben"]})
        self.assertEqual(g.status_code, 200)
        self.assertIsNone(clients["Ava"].get(f"/api/events/{self.eid}/me").get_json()["reveal_chain"])

        # Organiser opens Reveal Party.
        rp = self.host.post(f"/api/events/{self.eid}/reveal-party", json={"enabled": True})
        self.assertEqual(rp.status_code, 200)
        me = clients["Ava"].get(f"/api/events/{self.eid}/me").get_json()
        self.assertEqual(len(me["reveal_chain"]), 3)
        self.assertIsNotNone(me["santa_guess_result"])

    def test_organiser_reauth_and_csv_export_no_spoilers(self):
        fresh = santa.app.test_client()
        self.assertFalse(fresh.get(f"/api/events/{self.eid}").get_json()["host"])
        self.assertEqual(fresh.post(f"/api/events/{self.eid}/host-login", json={"token": "bad"}).status_code, 403)
        self.assertEqual(
            fresh.post(f"/api/events/{self.eid}/host-login", json={"token": self.event["host_token"]}).status_code,
            200,
        )
        csv_resp = fresh.get(f"/api/events/{self.eid}/export-summary")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("text/csv", csv_resp.content_type)
        self.assertNotIn(b"receiver", csv_resp.data.lower())


if __name__ == "__main__":
    unittest.main()
