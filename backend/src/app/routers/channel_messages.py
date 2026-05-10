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
import uuid as _uuid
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
    reply_to_client_id: Optional[str] = None


class ChannelMessagePublic(BaseModel):
    id: str
    client_id: Optional[str] = None
    channel_id: str
    sender_username: str
    direction: str
    body: str
    iteration: int
    sent_at: Optional[datetime] = None
    received_at: Optional[datetime] = None
    edited_at: Optional[datetime] = None
    deleted_at: Optional[datetime] = None
    created_at: datetime
    attachments: list[AttachmentSummary] = []
    reactions: list["ReactionSummaryRef"] = []
    reply_to: Optional["ReplyPreviewRef"] = None


from app.routers.conversations import (  # noqa: E402
    ReactionSummary as ReactionSummaryRef,
    ReplyPreview as ReplyPreviewRef,
)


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


def _resolve_channel_reply_target(
    db: DbSession, channel_id: str, reply_to_client_id: Optional[str]
) -> Optional[dict]:
    """Validate a reply target in a channel and snapshot it for the envelope."""
    if not reply_to_client_id:
        return None
    target = db.exec(
        select(ChannelMessage)
        .where(ChannelMessage.channel_id == channel_id)
        .where(ChannelMessage.client_id == reply_to_client_id)
    ).first()
    if target is None or target.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="reply_target_not_found",
        )
    from app.routers.conversations import REPLY_PREVIEW_MAX

    return {
        "client_id": reply_to_client_id,
        "preview_body": (target.body or "")[:REPLY_PREVIEW_MAX],
        "sender_username": target.sender_username,
    }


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
    from app.routers.conversations import _reactions_for

    is_deleted = message.deleted_at is not None
    reply_to = None
    if (
        message.reply_to_client_id
        and message.reply_to_sender_username is not None
    ):
        reply_to = ReplyPreviewRef(
            client_id=message.reply_to_client_id,
            preview_body=message.reply_to_preview or "",
            sender_username=message.reply_to_sender_username,
        )
    return ChannelMessagePublic(
        id=message.id,
        client_id=message.client_id,
        channel_id=message.channel_id,
        sender_username=message.sender_username,
        direction=message.direction,
        body="" if is_deleted else message.body,
        iteration=message.iteration,
        sent_at=message.sent_at,
        received_at=message.received_at,
        edited_at=message.edited_at,
        deleted_at=message.deleted_at,
        created_at=message.created_at,
        attachments=[]
        if is_deleted
        else [
            AttachmentSummary(
                id=a.id, filename=a.filename, mime=a.mime, size=a.size
            )
            for a in rows
        ],
        reactions=_reactions_for(
            db, target_kind="channel", client_message_id=message.client_id
        ),
        reply_to=reply_to,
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

    # Reply target: only allow replying to a message in this channel.
    reply_snapshot = _resolve_channel_reply_target(
        db, channel_id, payload.reply_to_client_id
    )

    # Cross-device handle: every receiving device anchors the same
    # logical channel message on the same `client_id`, so future edit /
    # delete / reaction envelopes can target it on every machine.
    client_id = _uuid.uuid4().hex

    # Encrypt a JSON wrapper so attachment metadata stays under the
    # group cipher (the relay only sees the outer ciphertext).
    inner_obj: dict = {
        "body": payload.body,
        "client_id": client_id,
        "attachments": _envelope_attachments(attachments),
    }
    if reply_snapshot is not None:
        inner_obj["reply_to"] = reply_snapshot
    inner = json.dumps(inner_obj).encode("utf-8")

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
        client_id=client_id,
        sender_username=identity.username,
        direction="outgoing",
        body=payload.body,
        distribution_id=ciphertext.distribution_id,
        iteration=ciphertext.iteration,
        sent_at=_utcnow(),
        reply_to_client_id=(
            reply_snapshot["client_id"] if reply_snapshot else None
        ),
        reply_to_preview=(
            reply_snapshot["preview_body"] if reply_snapshot else None
        ),
        reply_to_sender_username=(
            reply_snapshot["sender_username"] if reply_snapshot else None
        ),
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


# ── Edit / delete / reaction (channel) ──────────────────────────────────────


class EditChannelMessageRequest(BaseModel):
    body: str = Field(min_length=1, max_length=8192)


class ChannelReactionRequest(BaseModel):
    emoji: str = Field(min_length=1, max_length=32)


def _own_outgoing_channel_message_or_403(
    db: DbSession, channel_id: str, client_id: str
) -> ChannelMessage:
    row = db.exec(
        select(ChannelMessage)
        .where(ChannelMessage.channel_id == channel_id)
        .where(ChannelMessage.client_id == client_id)
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="message_not_found",
        )
    if row.direction != "outgoing":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="cannot_mutate_other_users_messages",
        )
    if row.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="message_already_deleted",
        )
    return row


async def _fan_out_channel_mutate(
    db: DbSession,
    identity: Identity,
    channel: Channel,
    payload_obj: dict,
) -> None:
    """Send a small mutate envelope (edit/delete/reaction) to every
    channel-member device + every own sibling. Reuses the per-device
    sessions that the original send established.
    """
    from app.routers.conversations import (
        _ensure_own_sibling_contacts,
        send_one_to_one_payload,
    )

    payload_bytes = json.dumps(payload_obj).encode("utf-8")
    members = db.exec(
        select(ChannelMember).where(ChannelMember.channel_id == channel.id)
    ).all()
    peers = [m.username for m in members if m.username != identity.username]
    for peer_username in peers:
        peer_contacts = db.exec(
            select(Contact)
            .where(Contact.username == peer_username)
            .order_by(Contact.device_id.asc())  # type: ignore[union-attr]
        ).all()
        for contact in peer_contacts:
            try:
                await send_one_to_one_payload(
                    db, identity, contact, payload_bytes
                )
            except HTTPException as error:
                log.info(
                    "channel mutate to %s (device %s) failed: %s",
                    peer_username,
                    contact.device_id,
                    getattr(error, "detail", error),
                )

    siblings = _ensure_own_sibling_contacts(db, identity)
    for sibling in siblings:
        try:
            await send_one_to_one_payload(
                db, identity, sibling, payload_bytes
            )
        except HTTPException as error:
            log.info(
                "channel mutate self-sync to own device %s failed: %s",
                sibling.device_id,
                getattr(error, "detail", error),
            )


@router.patch(
    "/channels/{channel_id}/messages/{client_id}",
    response_model=ChannelMessagePublic,
)
async def edit_channel_message(
    channel_id: str,
    client_id: str,
    payload: EditChannelMessageRequest,
    db: DbSession = Depends(get_session),
) -> ChannelMessagePublic:
    from app.routers.conversations import (
        KIND_EDIT_CHANNEL_MESSAGE,
        publish_messages_changed,
    )

    identity = _require_identity(db)
    channel = _require_channel(db, channel_id)
    _require_membership(db, channel, identity.username)
    row = _own_outgoing_channel_message_or_403(db, channel_id, client_id)

    new_body = payload.body
    await _fan_out_channel_mutate(
        db,
        identity,
        channel,
        {
            "kind": KIND_EDIT_CHANNEL_MESSAGE,
            "client_id": client_id,
            "body": new_body,
        },
    )

    row.body = new_body
    row.edited_at = _utcnow()
    db.add(row)
    db.commit()
    db.refresh(row)
    publish_messages_changed(scope="channel", channel_id=channel_id)
    return _to_public(row, db)


@router.delete(
    "/channels/{channel_id}/messages/{client_id}",
    response_model=ChannelMessagePublic,
)
async def delete_channel_message(
    channel_id: str,
    client_id: str,
    db: DbSession = Depends(get_session),
) -> ChannelMessagePublic:
    from app.routers.conversations import (
        KIND_DELETE_CHANNEL_MESSAGE,
        publish_messages_changed,
    )

    identity = _require_identity(db)
    channel = _require_channel(db, channel_id)
    _require_membership(db, channel, identity.username)
    row = _own_outgoing_channel_message_or_403(db, channel_id, client_id)

    await _fan_out_channel_mutate(
        db,
        identity,
        channel,
        {
            "kind": KIND_DELETE_CHANNEL_MESSAGE,
            "client_id": client_id,
        },
    )

    row.body = ""
    row.deleted_at = _utcnow()
    db.add(row)
    for att in db.exec(
        select(Attachment).where(Attachment.channel_message_id == row.id)
    ).all():
        db.delete(att)
    db.commit()
    db.refresh(row)
    publish_messages_changed(scope="channel", channel_id=channel_id)
    return _to_public(row, db)


@router.post(
    "/channels/{channel_id}/messages/{client_id}/reactions",
    response_model=ChannelMessagePublic,
)
async def add_channel_reaction(
    channel_id: str,
    client_id: str,
    payload: ChannelReactionRequest,
    db: DbSession = Depends(get_session),
) -> ChannelMessagePublic:
    from app.routers.conversations import (
        KIND_REACTION,
        _upsert_reaction,
        publish_messages_changed,
    )

    identity = _require_identity(db)
    channel = _require_channel(db, channel_id)
    _require_membership(db, channel, identity.username)
    row = db.exec(
        select(ChannelMessage)
        .where(ChannelMessage.channel_id == channel_id)
        .where(ChannelMessage.client_id == client_id)
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="message_not_found",
        )

    await _fan_out_channel_mutate(
        db,
        identity,
        channel,
        {
            "kind": KIND_REACTION,
            "target_kind": "channel",
            "client_message_id": client_id,
            "emoji": payload.emoji,
            "action": "add",
        },
    )

    _upsert_reaction(
        db,
        target_kind="channel",
        client_message_id=client_id,
        reactor_username=identity.username,
        emoji=payload.emoji,
    )
    db.commit()
    db.refresh(row)
    publish_messages_changed(scope="channel", channel_id=channel_id)
    return _to_public(row, db)


@router.delete(
    "/channels/{channel_id}/messages/{client_id}/reactions/{emoji}",
    response_model=ChannelMessagePublic,
)
async def remove_channel_reaction(
    channel_id: str,
    client_id: str,
    emoji: str,
    db: DbSession = Depends(get_session),
) -> ChannelMessagePublic:
    from app.routers.conversations import (
        KIND_REACTION,
        _remove_reaction,
        publish_messages_changed,
    )

    identity = _require_identity(db)
    channel = _require_channel(db, channel_id)
    _require_membership(db, channel, identity.username)
    row = db.exec(
        select(ChannelMessage)
        .where(ChannelMessage.channel_id == channel_id)
        .where(ChannelMessage.client_id == client_id)
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="message_not_found",
        )

    await _fan_out_channel_mutate(
        db,
        identity,
        channel,
        {
            "kind": KIND_REACTION,
            "target_kind": "channel",
            "client_message_id": client_id,
            "emoji": emoji,
            "action": "remove",
        },
    )

    _remove_reaction(
        db,
        target_kind="channel",
        client_message_id=client_id,
        reactor_username=identity.username,
        emoji=emoji,
    )
    db.commit()
    db.refresh(row)
    publish_messages_changed(scope="channel", channel_id=channel_id)
    return _to_public(row, db)
