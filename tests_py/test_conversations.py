from __future__ import annotations

import json

from conftest import register

from app import labels

CID = "11111111-2222-3333-4444-555555555555"
MSGS = [{"id": "m1", "role": "user", "content": "hi", "createdAt": 1},
        {"id": "m2", "role": "assistant", "content": "hello", "meta": {"label": "unrestricted"}, "createdAt": 2}]


def create(client, cid=CID, **fields):
    return client.post("/api/conversations", json={"id": cid, "title": "First chat", **fields})


def test_requires_login(client):
    assert client.get("/api/conversations").status_code == 401
    assert create(client).status_code == 401


def test_crud_roundtrip(client, outbox):
    register(client, outbox)
    r = create(client, messages=MSGS)
    assert r.status_code == 201 and r.json()["messages"][1]["content"] == "hello"
    assert create(client).status_code == 409   # duplicate id

    listed = client.get("/api/conversations").json()
    assert [c["id"] for c in listed] == [CID] and "messages" not in listed[0]

    r = client.patch(f"/api/conversations/{CID}", json={"title": "  Renamed \n chat ", "starred": True})
    assert r.json()["title"] == "Renamed chat" and r.json()["starred"] is True

    assert client.delete(f"/api/conversations/{CID}").status_code == 204
    assert client.get(f"/api/conversations/{CID}").status_code == 404


def test_new_messages_move_chat_to_top(client, outbox):
    register(client, outbox)
    a = create(client, cid="aaaaaaaa-0000").json()
    create(client, cid="bbbbbbbb-0000")
    client.patch(f"/api/conversations/{a['id']}", json={"messages": MSGS})
    assert client.get("/api/conversations").json()[0]["id"] == a["id"]


def test_users_cannot_see_each_others_chats(client, outbox):
    register(client, outbox, email="one@westpoint.edu")
    create(client)
    client.post("/api/auth/logout")
    register(client, outbox, email="two@westpoint.edu")
    assert client.get("/api/conversations").json() == []
    assert client.get(f"/api/conversations/{CID}").status_code == 404
    assert client.patch(f"/api/conversations/{CID}", json={"title": "pwned"}).status_code == 404
    assert client.delete(f"/api/conversations/{CID}").status_code == 404


def test_pii_and_cui_are_never_stored(client, outbox):
    register(client, outbox)
    assert create(client, label="pii").status_code == 409
    assert create(client, label="cui").status_code == 409
    assert client.get("/api/conversations").json() == []


def test_server_side_gate_label_overrides_client_label(client, outbox):
    """A client that lies about the label still can't store a CUI chat."""
    register(client, outbox)
    r = client.post("/api/chat", json={"session_id": CID, "message": "CUI report on grid 18TWL1234567890"})
    assert r.status_code == 200
    assert create(client, label="unrestricted").status_code == 409


def test_escalating_saved_chat_to_pii_deletes_it(client, outbox):
    register(client, outbox)
    create(client, messages=MSGS)
    r = client.patch(f"/api/conversations/{CID}", json={"label": "pii", "messages": MSGS})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_stored"
    assert client.get(f"/api/conversations/{CID}").status_code == 404


def test_labels_only_escalate(client, outbox):
    register(client, outbox)
    create(client, label="official")
    r = client.patch(f"/api/conversations/{CID}", json={"label": "unrestricted"})
    assert r.json()["label"] == "official"


def test_delete_all(client, outbox):
    register(client, outbox)
    create(client, cid="aaaaaaaa-0001")
    create(client, cid="aaaaaaaa-0002")
    assert client.delete("/api/conversations").status_code == 204
    assert client.get("/api/conversations").json() == []


def test_invalid_payloads_rejected(client, outbox):
    register(client, outbox)
    assert create(client, cid="bad id!").status_code == 422
    assert create(client, label="classified").status_code == 422
    bad = [{"id": "m", "role": "system", "content": "x"}]
    assert create(client, messages=bad).status_code == 422


def test_chat_requires_login_and_streams_for_users(client, outbox):
    body = {"session_id": CID, "message": "Summarize mission command"}
    assert client.post("/api/chat", json=body).status_code == 401
    register(client, outbox)
    r = client.post("/api/chat", json=body)
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    assert events[0]["type"] == "policy" and events[-1]["type"] == "done"


def test_saved_label_survives_restart(client, outbox):
    """After the in-memory labels reset, the stored label still applies."""
    register(client, outbox)
    create(client, label="official")
    labels.clear()
    r = client.post("/api/chat", json={"session_id": CID, "message": "Write a Python script"})
    policy = json.loads(r.text.splitlines()[0][6:])
    assert policy["label"] == "official"
