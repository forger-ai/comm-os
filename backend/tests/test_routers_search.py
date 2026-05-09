from __future__ import annotations

from datetime import datetime, timezone

from sqlmodel import Session as DbSession

from app.database import engine
from app.models import (
    Channel,
    ChannelMessage,
    Contact,
    Identity,
    Message,
    Workspace,
    WorkspaceMember,
)


def _seed_identity(client, username="alice_t"):
    return client.post(
        "/api/identity/init",
        json={"username": username, "display_name": "Alice T"},
    )


def _insert_one_to_one(body: str, contact_username: str = "bob_t") -> str:
    """Insert a Contact + 1:1 Message directly. Returns the message id.

    The Contact is created on first call for a given username, reused
    after that, so callers can insert many messages cheaply.
    """
    from sqlmodel import select

    with DbSession(engine) as s:
        contact = s.exec(
            select(Contact).where(Contact.username == contact_username)
        ).first()
        if contact is None:
            contact = Contact(
                username=contact_username,
                display_name=contact_username,
                identity_public_key=b"\x01" * 32,
            )
            s.add(contact)
            s.flush()
        message = Message(
            contact_id=contact.id,
            direction="outgoing",
            body=body,
            status="sent",
            sent_at=datetime.now(timezone.utc),
        )
        s.add(message)
        s.commit()
        return message.id


def _insert_channel_message(
    body: str,
    sender_username: str = "alice_t",
    workspace_name: str = "Empresa SA",
    channel_name: str = "general",
) -> dict[str, str]:
    """Insert Workspace + Channel + ChannelMessage. Returns ids."""
    with DbSession(engine) as s:
        workspace = Workspace(name=workspace_name, owner_username=sender_username)
        s.add(workspace)
        s.flush()
        s.add(
            WorkspaceMember(
                workspace_id=workspace.id,
                username=sender_username,
                role="owner",
            )
        )
        channel = Channel(
            workspace_id=workspace.id,
            name=channel_name,
            created_by_username=sender_username,
        )
        s.add(channel)
        s.flush()
        message = ChannelMessage(
            channel_id=channel.id,
            sender_username=sender_username,
            direction="outgoing",
            body=body,
            distribution_id=b"\x00" * 16,
            iteration=0,
            sent_at=datetime.now(timezone.utc),
        )
        s.add(message)
        s.commit()
        return {
            "workspace_id": workspace.id,
            "channel_id": channel.id,
            "message_id": message.id,
        }


def test_whitespace_query_rejected(client):
    _seed_identity(client)
    response = client.get("/api/search", params={"q": "   "})
    # Pydantic's min_length sees the whitespace as length-3 so passes, the
    # router itself rejects the post-strip empty query with 400.
    assert response.status_code == 400
    assert response.json()["detail"] == "empty_query"


def test_missing_query_rejected(client):
    _seed_identity(client)
    response = client.get("/api/search")
    assert response.status_code == 422


def test_no_results(client):
    _seed_identity(client)
    response = client.get("/api/search", params={"q": "presupuesto"})
    assert response.status_code == 200
    assert response.json() == []


def test_finds_one_to_one_message(client):
    _seed_identity(client)
    msg_id = _insert_one_to_one("hablamos del presupuesto Q2 manana")

    response = client.get("/api/search", params={"q": "presupuesto"})
    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    hit = body[0]
    assert hit["kind"] == "1to1"
    assert hit["message_id"] == msg_id
    assert hit["contact_username"] == "bob_t"
    assert hit["body"].startswith("hablamos del presupuesto")
    assert "<mark>presupuesto</mark>" in hit["snippet"]


def test_finds_channel_message_with_workspace_context(client):
    _seed_identity(client)
    refs = _insert_channel_message(
        "movemos el deploy del lunes para el martes",
        workspace_name="Acme",
        channel_name="ops",
    )

    response = client.get("/api/search", params={"q": "deploy"})
    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    hit = body[0]
    assert hit["kind"] == "channel"
    assert hit["message_id"] == refs["message_id"]
    assert hit["channel_id"] == refs["channel_id"]
    assert hit["channel_name"] == "ops"
    assert hit["workspace_id"] == refs["workspace_id"]
    assert hit["workspace_name"] == "Acme"
    assert "<mark>deploy</mark>" in hit["snippet"]


def test_returns_both_kinds_in_one_query(client):
    _seed_identity(client)
    _insert_one_to_one("hablamos del presupuesto Q2 manana")
    _insert_channel_message("presupuesto del area de marketing")

    response = client.get("/api/search", params={"q": "presupuesto"})
    assert response.status_code == 200
    body = response.json()
    kinds = sorted(h["kind"] for h in body)
    assert kinds == ["1to1", "channel"]


def test_prefix_match_is_supported(client):
    _seed_identity(client)
    _insert_one_to_one("alquiler del proximo mes")

    response = client.get("/api/search", params={"q": "alquil"})
    assert response.status_code == 200
    assert len(response.json()) == 1


def test_multi_token_query_uses_all_tokens(client):
    _seed_identity(client)
    _insert_one_to_one("presupuesto de Q2 cerrado")
    _insert_one_to_one("contrato de Q1 firmado")

    response = client.get("/api/search", params={"q": "presupuesto Q2"})
    assert response.status_code == 200
    bodies = [h["body"] for h in response.json()]
    assert any("presupuesto de Q2" in b for b in bodies)
    assert all("Q1" not in b for b in bodies)


def test_limit_caps_results(client):
    _seed_identity(client)
    for i in range(5):
        _insert_one_to_one(f"item presupuesto numero {i}")

    response = client.get(
        "/api/search", params={"q": "presupuesto", "limit": 2}
    )
    assert len(response.json()) == 2


def test_punctuation_in_query_is_sanitized(client):
    """A query like 'q2!' should not blow up FTS syntax — we sanitize tokens."""
    _seed_identity(client)
    _insert_one_to_one("plan Q2 cerrado")

    response = client.get("/api/search", params={"q": "Q2!"})
    assert response.status_code == 200
    assert len(response.json()) == 1


def test_message_delete_removes_from_index(client):
    _seed_identity(client)
    msg_id = _insert_one_to_one("texto de prueba que vamos a borrar")

    response = client.get("/api/search", params={"q": "borrar"})
    assert len(response.json()) == 1

    # Delete via direct SQL (no API for this); the trigger should evict.
    from sqlalchemy import text
    with DbSession(engine) as s:
        s.execute(text("DELETE FROM message WHERE id = :id"), {"id": msg_id})
        s.commit()

    response = client.get("/api/search", params={"q": "borrar"})
    assert response.json() == []


def test_message_update_reflects_in_index(client):
    _seed_identity(client)
    msg_id = _insert_one_to_one("texto original")

    response = client.get("/api/search", params={"q": "original"})
    assert len(response.json()) == 1

    from sqlalchemy import text
    with DbSession(engine) as s:
        s.execute(
            text("UPDATE message SET body = :new WHERE id = :id"),
            {"new": "texto reescrito por completo", "id": msg_id},
        )
        s.commit()

    assert client.get("/api/search", params={"q": "original"}).json() == []
    assert len(client.get("/api/search", params={"q": "reescrito"}).json()) == 1
