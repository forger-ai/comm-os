from __future__ import annotations

from app import relay_client
from app.crypto import (
    generate_identity,
    generate_one_time_prekeys,
    generate_signed_prekey,
)


def _init(client, username="alice_t", display_name="Alice T"):
    return client.post(
        "/api/identity/init",
        json={"username": username, "display_name": display_name},
    )


def _add_contact(client, mock_relay, username):
    other = generate_identity()
    spk = generate_signed_prekey(other.signing_private_key, key_id=1)
    opk = generate_one_time_prekeys(1)[0]
    mock_relay.fetch_bundle_handler.return_value = relay_client.FetchedBundle(
        username=username,
        display_name=f"{username} display",
        registration_id=other.registration_id,
        identity_public_key=other.identity_public_key,
        signing_public_key=other.signing_public_key,
        signed_prekey=relay_client.FetchedSignedPreKey(
            key_id=spk.key_id,
            public_key=spk.public_key,
            signature=spk.signature,
        ),
        one_time_prekey=relay_client.FetchedOneTimePreKey(
            key_id=opk.key_id, public_key=opk.public_key
        ),
    )
    response = client.post("/api/contacts", json={"username": username})
    assert response.status_code == 201, response.text


def test_create_workspace_returns_owner_membership(client):
    _init(client)
    response = client.post("/api/workspaces", json={"name": "Empresa SA"})
    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "Empresa SA"
    assert body["owner_username"] == "alice_t"
    assert body["role"] == "owner"

    # Listing returns it.
    listed = client.get("/api/workspaces").json()
    assert len(listed) == 1
    assert listed[0]["id"] == body["id"]


def test_create_workspace_409_when_no_identity(client):
    response = client.post("/api/workspaces", json={"name": "Empresa SA"})
    assert response.status_code == 409


def test_create_workspace_rejects_empty_name(client):
    _init(client)
    response = client.post("/api/workspaces", json={"name": ""})
    assert response.status_code == 422


def test_get_workspace_403_when_not_member(client):
    _init(client)
    workspace = client.post(
        "/api/workspaces", json={"name": "X"}
    ).json()
    # Pretend we are someone else by deleting the owner row.
    from app.database import engine
    from app.models import WorkspaceMember
    from sqlmodel import Session as DbSession, delete

    with DbSession(engine) as s:
        s.execute(
            delete(WorkspaceMember).where(
                WorkspaceMember.workspace_id == workspace["id"]
            )
        )
        s.commit()

    response = client.get(f"/api/workspaces/{workspace['id']}")
    assert response.status_code == 403
    assert response.json()["detail"] == "not_a_workspace_member"


def test_get_workspace_404_for_missing_id(client):
    _init(client)
    response = client.get("/api/workspaces/missing-uuid")
    assert response.status_code == 404


def test_add_workspace_member_requires_owner(client, mock_relay):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()

    # Add bob_t as a contact, then add to workspace.
    _add_contact(client, mock_relay, "bob_t")
    add = client.post(
        f"/api/workspaces/{workspace['id']}/members",
        json={"username": "bob_t"},
    )
    assert add.status_code == 201

    members = client.get(
        f"/api/workspaces/{workspace['id']}/members"
    ).json()
    assert sorted(m["username"] for m in members) == ["alice_t", "bob_t"]
    assert {m["role"] for m in members} == {"owner", "member"}


def test_add_workspace_member_rejects_non_contact(client):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    response = client.post(
        f"/api/workspaces/{workspace['id']}/members",
        json={"username": "ghost_t"},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "not_a_contact"


def test_add_workspace_member_409_on_duplicate(client, mock_relay):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    _add_contact(client, mock_relay, "bob_t")
    client.post(
        f"/api/workspaces/{workspace['id']}/members",
        json={"username": "bob_t"},
    )
    second = client.post(
        f"/api/workspaces/{workspace['id']}/members",
        json={"username": "bob_t"},
    )
    assert second.status_code == 409


def test_remove_workspace_member_204(client, mock_relay):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    _add_contact(client, mock_relay, "bob_t")
    client.post(
        f"/api/workspaces/{workspace['id']}/members",
        json={"username": "bob_t"},
    )

    removed = client.delete(f"/api/workspaces/{workspace['id']}/members/bob_t")
    assert removed.status_code == 204
    members = client.get(f"/api/workspaces/{workspace['id']}/members").json()
    assert [m["username"] for m in members] == ["alice_t"]


def test_remove_workspace_member_rejects_owner_self_removal(client):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    response = client.delete(
        f"/api/workspaces/{workspace['id']}/members/alice_t"
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "cannot_remove_owner"


def test_create_channel_owner_only(client):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    response = client.post(
        f"/api/workspaces/{workspace['id']}/channels",
        json={"name": "general"},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "general"
    assert body["created_by_username"] == "alice_t"


def test_create_channel_rejects_invalid_name(client):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    response = client.post(
        f"/api/workspaces/{workspace['id']}/channels",
        json={"name": "Has Spaces"},
    )
    assert response.status_code == 422


def test_create_channel_rejects_duplicate_name(client):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    client.post(
        f"/api/workspaces/{workspace['id']}/channels", json={"name": "general"}
    )
    second = client.post(
        f"/api/workspaces/{workspace['id']}/channels", json={"name": "general"}
    )
    assert second.status_code == 409


def test_list_channels_returns_in_creation_order(client):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    client.post(
        f"/api/workspaces/{workspace['id']}/channels", json={"name": "general"}
    )
    client.post(
        f"/api/workspaces/{workspace['id']}/channels", json={"name": "random"}
    )

    listed = client.get(
        f"/api/workspaces/{workspace['id']}/channels"
    ).json()
    assert [c["name"] for c in listed] == ["general", "random"]


def test_add_channel_member_must_be_workspace_member(client, mock_relay):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    channel = client.post(
        f"/api/workspaces/{workspace['id']}/channels", json={"name": "general"}
    ).json()

    _add_contact(client, mock_relay, "bob_t")
    # bob is in contacts but NOT in the workspace yet.
    rejected = client.post(
        f"/api/channels/{channel['id']}/members",
        json={"username": "bob_t"},
    )
    assert rejected.status_code == 400
    assert rejected.json()["detail"] == "not_a_workspace_member"

    client.post(
        f"/api/workspaces/{workspace['id']}/members",
        json={"username": "bob_t"},
    )
    accepted = client.post(
        f"/api/channels/{channel['id']}/members",
        json={"username": "bob_t"},
    )
    assert accepted.status_code == 201

    members = client.get(f"/api/channels/{channel['id']}/members").json()
    assert sorted(m["username"] for m in members) == ["alice_t", "bob_t"]


def test_remove_member_from_workspace_also_removes_from_channels(
    client, mock_relay
):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    channel = client.post(
        f"/api/workspaces/{workspace['id']}/channels", json={"name": "general"}
    ).json()

    _add_contact(client, mock_relay, "bob_t")
    client.post(
        f"/api/workspaces/{workspace['id']}/members",
        json={"username": "bob_t"},
    )
    client.post(
        f"/api/channels/{channel['id']}/members",
        json={"username": "bob_t"},
    )

    client.delete(f"/api/workspaces/{workspace['id']}/members/bob_t")

    channel_members = client.get(
        f"/api/channels/{channel['id']}/members"
    ).json()
    assert [m["username"] for m in channel_members] == ["alice_t"]


def test_delete_workspace_cascades(client, mock_relay):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    channel = client.post(
        f"/api/workspaces/{workspace['id']}/channels", json={"name": "general"}
    ).json()
    _add_contact(client, mock_relay, "bob_t")
    client.post(
        f"/api/workspaces/{workspace['id']}/members",
        json={"username": "bob_t"},
    )
    client.post(
        f"/api/channels/{channel['id']}/members",
        json={"username": "bob_t"},
    )

    client.delete(f"/api/workspaces/{workspace['id']}")

    assert client.get(f"/api/workspaces/{workspace['id']}").status_code == 404
    assert client.get(f"/api/channels/{channel['id']}").status_code == 404
    assert client.get("/api/workspaces").json() == []


def test_delete_channel_owner_only(client):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    channel = client.post(
        f"/api/workspaces/{workspace['id']}/channels", json={"name": "general"}
    ).json()

    deleted = client.delete(f"/api/channels/{channel['id']}")
    assert deleted.status_code == 204
    assert client.get(f"/api/channels/{channel['id']}").status_code == 404


def test_get_channel_403_when_not_workspace_member(client):
    _init(client)
    workspace = client.post("/api/workspaces", json={"name": "X"}).json()
    channel = client.post(
        f"/api/workspaces/{workspace['id']}/channels", json={"name": "general"}
    ).json()

    # Strip alice from the workspace to simulate "not a member".
    from app.database import engine
    from app.models import WorkspaceMember
    from sqlmodel import Session as DbSession, delete

    with DbSession(engine) as s:
        s.execute(
            delete(WorkspaceMember).where(
                WorkspaceMember.workspace_id == workspace["id"]
            )
        )
        s.commit()

    response = client.get(f"/api/channels/{channel['id']}")
    assert response.status_code == 403
