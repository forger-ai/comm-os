from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional
from uuid import uuid4

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_uuid() -> str:
    return str(uuid4())


class Identity(SQLModel, table=True):
    """The local user's own identity. Exactly one row per installation.

    Multi-device addressing: a single user may run more than one device
    (laptop + desktop, etc.); each device has a separate identity row
    with its own keypair, pre-keys, and Double Ratchet sessions, but they
    share the same `username`. The `device_id` field disambiguates them
    on the wire (it is sent in `X-CommOs-Device-Id` to the relay and in
    every fan-out target). Legacy single-device installs are `device_id=1`.
    """

    id: str = Field(default_factory=new_uuid, primary_key=True)
    username: str = Field(index=True, unique=True)
    device_id: int = Field(default=1)
    display_name: str
    registration_id: int
    seed: Optional[bytes] = None
    identity_private_key: bytes
    identity_public_key: bytes
    signing_private_key: bytes
    signing_public_key: bytes
    state: Optional[bytes] = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class PreKey(SQLModel, table=True):
    """One-time pre-keys consumed during X3DH by remote contacts."""

    id: str = Field(default_factory=new_uuid, primary_key=True)
    key_id: int = Field(index=True, unique=True)
    private_key: bytes
    public_key: bytes
    consumed_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow)


class SignedPreKey(SQLModel, table=True):
    """Signed pre-keys, rotated periodically and signed by the identity key."""

    id: str = Field(default_factory=new_uuid, primary_key=True)
    key_id: int = Field(index=True, unique=True)
    private_key: bytes
    public_key: bytes
    signature: bytes
    created_at: datetime = Field(default_factory=utcnow)
    retired_at: Optional[datetime] = None


class Contact(SQLModel, table=True):
    """A remote user *device* the local identity can converse with.

    Multi-device addressing: each device of a peer is a separate Contact
    row. The pair `(username, device_id)` is unique. Single-device peers
    have exactly one row with `device_id=1`. The UI groups by username;
    the crypto layer uses the per-row session.
    """

    __table_args__ = (
        UniqueConstraint(
            "username",
            "device_id",
            name="uq_contact_username_device_id",
        ),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True)
    username: str = Field(index=True)
    device_id: int = Field(default=1, index=True)
    display_name: Optional[str] = None
    identity_public_key: bytes
    added_at: datetime = Field(default_factory=utcnow)


class HistorySyncImport(SQLModel, table=True):
    """Dedup record for history-sync offers we've already consumed.

    Source devices upload an encrypted backup blob to the relay and
    send us its `blob_id` via a `history_sync_offer` envelope. The
    same blob may arrive over multiple envelope paths (peer fan-out
    quirks during reconnects, manual re-sync), so we record every
    `blob_id` we've successfully imported and ignore repeats.
    """

    id: str = Field(default_factory=new_uuid, primary_key=True)
    blob_id: str = Field(index=True, unique=True)
    source_username: str
    source_device_id: int
    imported_at: datetime = Field(default_factory=utcnow)


class ContactVerification(SQLModel, table=True):
    """Out-of-band identity verification for a peer username.

    Verification is at the *username* level, not per Contact row,
    because all of a peer's devices share the same long-term identity
    keys (CommOs's seed-shared multi-device model). The
    `fingerprint_hash` snapshot lets future code detect identity-key
    rotation: if a peer ever publishes a different bundle, recomputing
    the safety number against the new key will not match the stored
    snapshot, and the UI can mark the verification stale.
    """

    __table_args__ = (
        UniqueConstraint(
            "username", name="uq_contact_verification_username"
        ),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True)
    username: str = Field(index=True)
    fingerprint_hash: str
    verified_at: datetime = Field(default_factory=utcnow)


class Session(SQLModel, table=True):
    """A Double Ratchet session bound to a contact."""

    id: str = Field(default_factory=new_uuid, primary_key=True)
    contact_id: str = Field(foreign_key="contact.id", index=True, unique=True)
    state: bytes
    initiated_by_us: bool = Field(default=False)
    updated_at: datetime = Field(default_factory=utcnow)


class Message(SQLModel, table=True):
    """A message in a 1:1 conversation, stored as plaintext after decryption.

    `client_id` is a sender-generated UUID that identifies the message
    *across devices*. The local `id` field differs per receiving device
    (each persisted row has its own primary key); edit / delete /
    reaction envelopes reference `client_id` so every device can locate
    the same logical message in its local DB.
    """

    id: str = Field(default_factory=new_uuid, primary_key=True)
    contact_id: str = Field(foreign_key="contact.id", index=True)
    client_id: Optional[str] = Field(default=None, index=True)
    direction: str
    body: str
    status: str = Field(default="queued", index=True)
    relay_message_id: Optional[str] = None
    sent_at: Optional[datetime] = None
    received_at: Optional[datetime] = None
    edited_at: Optional[datetime] = None
    deleted_at: Optional[datetime] = None
    # Reply / quote: snapshot of the referenced message at send time.
    # The pointer is not a FK because the original may not exist on
    # every receiving device (joined late, freshly-linked sibling,
    # etc.); the preview lets the bubble render the quote regardless.
    reply_to_client_id: Optional[str] = Field(default=None, index=True)
    reply_to_preview: Optional[str] = None
    reply_to_sender_username: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow, index=True)


# ── Fase 2: workspaces and channels ─────────────────────────────────────────


class Workspace(SQLModel, table=True):
    """A team / pyme / organizational unit. Channels live inside it."""

    id: str = Field(default_factory=new_uuid, primary_key=True)
    name: str
    owner_username: str = Field(index=True)
    created_at: datetime = Field(default_factory=utcnow)


class WorkspaceMember(SQLModel, table=True):
    """A user (the local identity or one of the local contacts) who belongs to a workspace.

    Membership is keyed by `username`. The local identity has `username`
    matching `Identity.username`; remote members reuse their public
    username and are expected to also exist as `Contact` rows.
    """

    __table_args__ = (
        UniqueConstraint("workspace_id", "username", name="uq_workspace_member"),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True)
    workspace_id: str = Field(foreign_key="workspace.id", index=True)
    username: str = Field(index=True)
    role: str = Field(default="member")
    added_at: datetime = Field(default_factory=utcnow)


class Channel(SQLModel, table=True):
    """A topic-scoped chat inside a workspace."""

    __table_args__ = (
        UniqueConstraint("workspace_id", "name", name="uq_channel_name"),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True)
    workspace_id: str = Field(foreign_key="workspace.id", index=True)
    name: str
    created_by_username: str
    created_at: datetime = Field(default_factory=utcnow)


class ChannelMember(SQLModel, table=True):
    """A workspace member explicitly added to a channel."""

    __table_args__ = (
        UniqueConstraint("channel_id", "username", name="uq_channel_member"),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True)
    channel_id: str = Field(foreign_key="channel.id", index=True)
    username: str = Field(index=True)
    added_at: datetime = Field(default_factory=utcnow)


class MyChannelKey(SQLModel, table=True):
    """My local sender-key state for a channel I send to.

    The state field holds the JSON-serialized SenderKeyState. The
    distributed_to field is the JSON list of peer usernames that have
    already received the SKDM for the current distribution_id.
    """

    __table_args__ = (
        UniqueConstraint("channel_id", name="uq_my_channel_key"),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True)
    channel_id: str = Field(foreign_key="channel.id", index=True)
    state_json: bytes
    distributed_to_json: bytes = Field(default=b"[]")
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class PeerChannelKey(SQLModel, table=True):
    """A peer's sender-key state for a channel I receive from.

    Keyed by (channel, sender, distribution_id). When a peer rotates
    their key, a new row is added; old rows stay so messages already
    queued under the previous distribution_id can still decrypt.
    """

    __table_args__ = (
        UniqueConstraint(
            "channel_id",
            "sender_username",
            "distribution_id",
            name="uq_peer_channel_key",
        ),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True)
    channel_id: str = Field(foreign_key="channel.id", index=True)
    sender_username: str = Field(index=True)
    distribution_id: bytes
    state_json: bytes
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class ChannelMessage(SQLModel, table=True):
    """A plaintext channel message in local history.

    `client_id` mirrors `Message.client_id`: a sender-issued UUID used
    as the cross-device handle for edit/delete/reaction envelopes.
    """

    id: str = Field(default_factory=new_uuid, primary_key=True)
    channel_id: str = Field(foreign_key="channel.id", index=True)
    client_id: Optional[str] = Field(default=None, index=True)
    sender_username: str = Field(index=True)
    direction: str
    body: str
    distribution_id: bytes
    iteration: int
    sent_at: Optional[datetime] = None
    received_at: Optional[datetime] = None
    edited_at: Optional[datetime] = None
    deleted_at: Optional[datetime] = None
    # Reply / quote — same semantics as Message.reply_to_*.
    reply_to_client_id: Optional[str] = Field(default=None, index=True)
    reply_to_preview: Optional[str] = None
    reply_to_sender_username: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow, index=True)


class Reaction(SQLModel, table=True):
    """An emoji reaction posted by some user on a message.

    Reactions key on the *cross-device* `client_message_id` (matching
    `Message.client_id` for 1:1 reactions or `ChannelMessage.client_id`
    for channel reactions). The same row appears on every device that
    received the reaction envelope; uniqueness on
    `(client_message_id, reactor_username, emoji)` keeps duplicates
    out of the UI when the same reaction lands via multiple paths
    (peer fan-out + sibling self-sync).
    """

    __table_args__ = (
        UniqueConstraint(
            "client_message_id",
            "reactor_username",
            "emoji",
            name="uq_reaction_message_user_emoji",
        ),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True)
    target_kind: str  # "1to1" | "channel"
    client_message_id: str = Field(index=True)
    reactor_username: str = Field(index=True)
    emoji: str
    created_at: datetime = Field(default_factory=utcnow)


class Attachment(SQLModel, table=True):
    """A file attached to a 1:1 or channel message.

    The file is encrypted on the local device with a random AES-256-GCM
    key (`aead_key`) before its ciphertext is uploaded to the relay's
    blob store under `relay_blob_id`. The plaintext path on disk is
    optional — outgoing attachments cache the original bytes there;
    incoming attachments populate the path on first download.
    """

    id: str = Field(default_factory=new_uuid, primary_key=True)
    message_id: Optional[str] = Field(
        default=None, foreign_key="message.id", index=True
    )
    channel_message_id: Optional[str] = Field(
        default=None, foreign_key="channelmessage.id", index=True
    )
    direction: str = Field(default="outgoing")
    filename: str
    mime: str = Field(default="application/octet-stream")
    size: int
    aead_key: bytes
    relay_blob_id: str
    local_path: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow, index=True)
