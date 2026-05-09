"""Channel messaging endpoints (Fase 2 — group send + history).

This router covers the active group-messaging surface that complements
the workspace and channel CRUD in `app.routers.workspaces`. Sending a
channel message:

1. Loads or generates the local sender's `SenderKeyState` for this
   channel, persisted as a `MyChannelKey` row.
2. For each channel member who has not yet received an SKDM for the
   current `distribution_id`, fans out a 1:1 SKDM via the existing
   Double Ratchet session (so the recipient can install the matching
   `PeerChannelKey` on their side).
3. Encrypts the plaintext body with `encrypt_group`, advances the chain
   key, and fans out the resulting `GroupCiphertext` to every channel
   member as a 1:1 envelope of kind=channel_message.
4. Persists the outgoing message in `ChannelMessage` for local history.

Reading the channel returns the local plaintext history (incoming and
outgoing) ordered by creation time. Incoming messages are produced by
`/api/conversations/pull` once it dispatches an SKDM (auto-creating the
workspace and channel as needed) and a channel ciphertext.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlmodel import Session as DbSession
from sqlmodel import select

from app.crypto import (
    deserialize_sender_state,
    distribution_from_state,
    encrypt_group,
    generate_sender_key,
    serialize_sender_state,
)
from app.database import get_session
from app.models import (
    Attachment,
    Channel,
    ChannelMember,
    ChannelMessage,
    Contact,
    Identity,
    MyChannelKey,
    Workspace,
    WorkspaceMember,
)
from app.routers.conversations import (
    KIND_CHANNEL_MESSAGE,
    KIND_SKDM,
    AttachmentSummary,
    _channel_associated_data,
    _ensure_own_sibling_contacts,
    _envelope_attachments,
    _resolve_outgoing_attachments,
    _utcnow,
    send_one_to_one_payload,
)
from sqlalchemy import select as sa_select

router = APIRouter(tags=["channel_messages"])

log = logging.getLogger(__name__)


class SendChannelMessageRequest(BaseModel):
    body: str = Field(default="", max_length=8192)
    attachment_ids: list[str] = Field(default_factory=list, max_length=10)


class ChannelMessagePublic(BaseModel):
    id: str
    channel_id: str
    sender_username: str
    direction: str
    body: str
    iteration: int
    sent_at: Optional[datetime] = None
    received_at: Optional[datetime] = None
    created_at: datetime
    attachments: list[AttachmentSummary] = []


class ChannelSendSummary(BaseModel):
    message: ChannelMessagePublic
    delivered_to: list[str]
    skdm_sent_to: list[str]
    skipped: list[str]


def _require_identity(db: DbSession) -> Identity:
    identity = db.exec(select(Identity).limit(1)).first()
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="identity_not_initialized",
        )
    return identity


def _require_channel(db: DbSession, channel_id: str) -> Channel:
    channel = db.get(Channel, channel_id)
    if channel is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="channel_not_found",
        )
    return channel


def _require_membership(db: DbSession, channel: Channel, username: str) -> None:
    member = db.exec(
        select(ChannelMember).where(
            ChannelMember.channel_id == channel.id,
            ChannelMember.username == username,
        )
    ).first()
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="not_a_channel_member",
        )


def _to_public(message: ChannelMessage, db: DbSession) -> ChannelMessagePublic:
    rows = db.exec(
        select(Attachment).where(
            Attachment.channel_message_id == message.id
        )
    ).all()
    return ChannelMessagePublic(
        id=message.id,
        channel_id=message.channel_id,
        sender_username=message.sender_username,
        direction=message.direction,
        body=message.body,
        iteration=message.iteration,
        sent_at=message.sent_at,
        received_at=message.received_at,
        created_at=message.created_at,
        attachments=[
            AttachmentSummary(
                id=a.id, filename=a.filename, mime=a.mime, size=a.size
            )
            for a in rows
        ],
    )


@router.get(
    "/channels/{channel_id}/messages",
    response_model=list[ChannelMessagePublic],
)
def list_channel_messages(
    channel_id: str,
    db: DbSession = Depends(get_session),
) -> list[ChannelMessagePublic]:
    identity = _require_identity(db)
    channel = _require_channel(db, channel_id)
    _require_membership(db, channel, identity.username)
    rows = db.exec(
        select(ChannelMessage)
        .where(ChannelMessage.channel_id == channel_id)
        .order_by(ChannelMessage.created_at.asc())
    ).all()
    return [_to_public(m, db) for m in rows]


@router.post(
    "/channels/{channel_id}/messages",
    response_model=ChannelSendSummary,
    status_code=status.HTTP_201_CREATED,
)
async def send_channel_message(
    channel_id: str,
    payload: SendChannelMessageRequest,
    db: DbSession = Depends(get_session),
) -> ChannelSendSummary:
    identity = _require_identity(db)
    channel = _require_channel(db, channel_id)
    _require_membership(db, channel, identity.username)
    workspace = db.get(Workspace, channel.workspace_id)
    if workspace is None:  # pragma: no cover - referential integrity
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="workspace_not_found",
        )

    # Load or mint my sender-key state for this channel.
    mck = db.exec(
        select(MyChannelKey).where(MyChannelKey.channel_id == channel_id)
    ).first()
    if mck is None:
        sender_state = generate_sender_key()
        mck = MyChannelKey(
            channel_id=channel_id,
            state_json=json.dumps(serialize_sender_state(sender_state)).encode(
                "utf-8"
            ),
            distributed_to_json=b"[]",
        )
        db.add(mck)
        db.flush()
    else:
        sender_state = deserialize_sender_state(
            json.loads(mck.state_json.decode("utf-8"))
        )

    # `distributed_to` tracks which `(peer_username, device_id)` tuples
    # have already received an SKDM for this distribution_id. The on-disk
    # format used to be bare usernames (pre-Fase B); migrate those at
    # read time to `username:1` so single-device peers stay in sync.
    raw_distributed = json.loads(mck.distributed_to_json.decode("utf-8") or "[]")
    distributed_to: set[str] = set()
    for entry in raw_distributed:
        if isinstance(entry, str):
            distributed_to.add(entry if ":" in entry else f"{entry}:1")

    # Build the SKDM template BEFORE encrypting so it captures the chain
    # at the iteration the recipient should bootstrap from.
    skdm_payload = {
        "kind": KIND_SKDM,
        "workspace_id": workspace.id,
        "workspace_name": workspace.name,
        "workspace_owner_username": workspace.owner_username,
        "channel_id": channel.id,
        "channel_name": channel.name,
        "distribution": distribution_from_state(sender_state).to_dict(),
    }

    if not payload.body.strip() and not payload.attachment_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="body_or_attachments_required",
        )

    attachments = _resolve_outgoing_attachments(db, payload.attachment_ids)

    # Encrypt a JSON wrapper so attachment metadata stays under the
    # group cipher (the relay only sees the outer ciphertext).
    inner = json.dumps(
        {
            "body": payload.body,
            "attachments": _envelope_attachments(attachments),
        }
    ).encode("utf-8")

    associated_data = _channel_associated_data(channel.id, identity.username)
    ciphertext = encrypt_group(sender_state, inner, associated_data)

    channel_message_payload = {
        "kind": KIND_CHANNEL_MESSAGE,
        "channel_id": channel.id,
        "ciphertext": ciphertext.to_dict(),
    }

    members = db.exec(
        select(ChannelMember).where(ChannelMember.channel_id == channel_id)
    ).all()
    peers = [m.username for m in members if m.username != identity.username]

    delivered_to: list[str] = []
    skdm_sent_to: list[str] = []
    skipped: list[str] = []

    for peer_username in peers:
        peer_contacts = db.exec(
            select(Contact)
            .where(Contact.username == peer_username)
            .order_by(Contact.device_id.asc())  # type: ignore[union-attr]
        ).all()
        if not peer_contacts:
            skipped.append(f"{peer_username}:no_contact")
            continue

        delivered_any = False
        skdm_any = False
        for contact in peer_contacts:
            target_token = f"{peer_username}:{contact.device_id}"
            try:
                if target_token not in distributed_to:
                    await send_one_to_one_payload(
                        db,
                        identity,
                        contact,
                        json.dumps(skdm_payload).encode("utf-8"),
                    )
                    distributed_to.add(target_token)
                    skdm_any = True

                await send_one_to_one_payload(
                    db,
                    identity,
                    contact,
                    json.dumps(channel_message_payload).encode("utf-8"),
                )
                delivered_any = True
            except HTTPException as error:
                log.warning(
                    "channel send to %s (device %s) failed: %s",
                    peer_username,
                    contact.device_id,
                    getattr(error, "detail", error),
                )
                skipped.append(
                    f"{peer_username}:{contact.device_id}:"
                    f"{getattr(error, 'detail', 'error')}"
                )
        if delivered_any:
            delivered_to.append(peer_username)
        if skdm_any:
            skdm_sent_to.append(peer_username)

    # Self-fan-out for channels: ship the same SKDM + ciphertext to my
    # own siblings. Their `_process_channel_message` flips direction to
    # `outgoing` because the sender_username matches their own
    # identity, so the channel history stays consistent across all of
    # the user's machines. SKDM is the same payload — the sibling
    # auto-creates the workspace + channel + members on receive (and
    # adds itself as a member), exactly as a peer would.
    siblings = _ensure_own_sibling_contacts(db, identity)
    sibling_delivered_any = False
    sibling_skdm_any = False
    for sibling in siblings:
        target_token = f"{identity.username}:{sibling.device_id}"
        try:
            if target_token not in distributed_to:
                await send_one_to_one_payload(
                    db,
                    identity,
                    sibling,
                    json.dumps(skdm_payload).encode("utf-8"),
                )
                distributed_to.add(target_token)
                sibling_skdm_any = True

            await send_one_to_one_payload(
                db,
                identity,
                sibling,
                json.dumps(channel_message_payload).encode("utf-8"),
            )
            sibling_delivered_any = True
        except HTTPException as error:
            log.warning(
                "channel self-sync to own device %s failed: %s",
                sibling.device_id,
                getattr(error, "detail", error),
            )
            skipped.append(
                f"{identity.username}:{sibling.device_id}:"
                f"{getattr(error, 'detail', 'error')}"
            )
    if sibling_delivered_any:
        delivered_to.append(identity.username)
    if sibling_skdm_any:
        skdm_sent_to.append(identity.username)

    # Persist the rotated sender state and the bookkeeping list.
    mck.state_json = json.dumps(serialize_sender_state(sender_state)).encode(
        "utf-8"
    )
    mck.distributed_to_json = json.dumps(sorted(distributed_to)).encode("utf-8")
    mck.updated_at = _utcnow()
    db.add(mck)

    message = ChannelMessage(
        channel_id=channel.id,
        sender_username=identity.username,
        direction="outgoing",
        body=payload.body,
        distribution_id=ciphertext.distribution_id,
        iteration=ciphertext.iteration,
        sent_at=_utcnow(),
    )
    db.add(message)
    db.flush()

    for attachment in attachments:
        attachment.channel_message_id = message.id
        db.add(attachment)

    db.commit()
    db.refresh(message)

    from app.realtime import publish_messages_changed
    publish_messages_changed(scope="channel", channel_id=channel.id)

    return ChannelSendSummary(
        message=_to_public(message, db),
        delivered_to=delivered_to,
        skdm_sent_to=skdm_sent_to,
        skipped=skipped,
    )
