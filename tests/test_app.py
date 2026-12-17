import pytest
import app as santa


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(santa, "DB", tmp_path / "secret-santa-test.db")
    santa.init()
    santa.app.config.update(TESTING=True, SECRET_KEY="test-secret")
    return santa.app.test_client()


def create_exchange(client):
    response = client.post("/api/events", json={
        "name": "Test Exchange",
        "host": "Organizer",
        "budget": 500,
        "password": "organiser-key-123",
    })
    assert response.status_code == 201
    return response.get_json()


def test_database_writes_persist(client):
    event = create_exchange(client)
    visitor = santa.app.test_client()
    response = visitor.get(f"/api/events/{event['id']}")
    assert response.status_code == 200
    assert response.get_json()["name"] == "Test Exchange"


def test_draw_is_private_and_has_no_self_assignments(client):
    event = create_exchange(client)
    participants = {}
    for name in ("Ava", "Ben", "Chris", "Dee"):
        participant = santa.app.test_client()
        response = participant.post(f"/api/events/{event['id']}/join", json={
            "name": name,
            "pin": "private-passphrase",
        })
        assert response.status_code == 201
        participant.put(f"/api/events/{event['id']}/wishlist", json={
            "wishlist": f"Gift ideas for {name}",
        })
        participants[name] = participant

    assert client.post(f"/api/events/{event['id']}/draw", json={}).status_code == 200
    recipients = set()
    for giver, participant in participants.items():
        result = participant.get(f"/api/events/{event['id']}/me")
        assert result.status_code == 200
        recipient = result.get_json()["recipient"]
        assert recipient is not None
        assert recipient["name"] != giver
        recipients.add(recipient["name"])
    assert len(recipients) == len(participants)
    assert client.post(f"/api/events/{event['id']}/draw", json={}).status_code == 409


def test_organiser_can_reauthenticate(client):
    event = create_exchange(client)
    fresh = santa.app.test_client()
    assert fresh.get(f"/api/events/{event['id']}").get_json()["host"] is False
    response = fresh.post(f"/api/events/{event['id']}/host-login", json={
        "token": "organiser-key-123",
    })
    assert response.status_code == 200
    assert fresh.get(f"/api/events/{event['id']}").get_json()["host"] is True


def test_participant_cannot_join_after_draw(client):
    event = create_exchange(client)
    for name in ("Ava", "Ben", "Chris"):
        participant = santa.app.test_client()
        assert participant.post(f"/api/events/{event['id']}/join", json={
            "name": name,
            "pin": "private-passphrase",
        }).status_code == 201
    assert client.post(f"/api/events/{event['id']}/draw", json={}).status_code == 200
    late = santa.app.test_client().post(f"/api/events/{event['id']}/join", json={
        "name": "Late",
        "pin": "private-passphrase",
    })
    assert late.status_code == 409
