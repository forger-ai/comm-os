"""Conversation send + history + pull.

Orchestrates the cryptographic primitives (X3DH + Double Ratchet) and the
relay client into a usable HTTP surface for the frontend.

Every encrypted 1:1 payload is wrapped in a small JSON envelope
`{"kind": ..., ...}` so the same Double Ratchet session can carry
direct user messages, sender-key distribution messages (SKDMs), and
encrypted channel ciphertexts. Plaintext that doesn't parse as JSON is
treated as a legacy user message for backward compatibility.
"""

from __future__ import annotations

import base64
import json
import logging
import uuid as _uuid
from datetime import datetime, timezone
from typing import Any, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey
from pydantic import BaseModel, Field
from sqlmodel import Session as DbSession
from sqlmodel import select

from app.crypto import (
    GroupAuthenticationFailed,
    GroupCiphertext,
    GroupDecryptionFailed,
    GroupKeyUnavailable,
    GroupOutOfOrder,
    Ratchet,
    ReceiverState,
    SenderKeyDistribution,
    WireMessage,
    decrypt_group,
    derive_active,
    derive_passive,
    receiver_from_distribution,
    start_active,
    start_passive,
)
from app.database import get_session
from app.realtime import local_event_bus, publish_messages_changed
from app.models import (
    Attachment,
    Channel,
    ChannelMember,
    ChannelMessage,
    Contact,
    Identity,
    Message,
    PeerChannelKey,
    PreKey,
    Reaction,
    Session as SessionRow,
    SignedPreKey,
    Workspace,
    WorkspaceMember,
)
from app.relay_client import (
    FetchedBundle,
    PendingRelayMessage,
    RelayBundleNotFound,
    RelayCredentials,
    RelayError,
    RelayRecipientUnknown,
    RelayUnauthorized,
    RelayUnavailable,
    fetch_bundle as relay_fetch_bundle,
    fetch_bundles as relay_fetch_bundles,
    post_message as relay_post_message,
    pull_pending as relay_pull_pending,
)

router = APIRouter(prefix="/conversations", tags=["conversations"])

log = logging.getLogger(__name__)

ENVELOPE_VERSION = 1

# Inner-payload kinds. The bytes encrypted by the 1:1 ratchet are JSON
# of {"kind": ..., ...}. Legacy plaintext (no JSON wrapper) is treated as
# a user_message body.
KIND_USER_MESSAGE = "user_message"
KIND_SKDM = "skdm"
KIND_CHANNEL_MESSAGE = "channel_message"
KIND_SELF_SYNC_MESSAGE = "self_sync_message"
KIND_EDIT_USER_MESSAGE = "edit_user_message"
KIND_DELETE_USER_MESSAGE = "delete_user_message"
KIND_EDIT_CHANNEL_MESSAGE = "edit_channel_message"
KIND_DELETE_CHANNEL_MESSAGE = "delete_channel_message"
KIND_REACTION = "reaction"
KIND_HISTORY_SYNC_OFFER = "history_sync_offer"


class SendMessageRequest(BaseModel):
    body: str = Field(default="", max_length=8192)
    attachment_ids: list[str] = Field(default_factory=list, max_length=10)
    reply_to_client_id: Optional[str] = None


REPLY_PREVIEW_MAX = 200


class AttachmentSummary(BaseModel):
    id: str
    filename: str
    mime: str
    size: int


class ReactionSummary(BaseModel):
    emoji: str
    reactor_username: str


class ReplyPreview(BaseModel):
    client_id: str
    preview_body: str
    sender_username: str


class MessagePublic(BaseModel):
    id: str
    client_id: Optional[str] = None
    direction: str
    body: str
    status: str
    created_at: datetime
    sent_at: Optional[datetime] = None
    received_at: Optional[datetime] = None
    edited_at: Optional[datetime] = None
    deleted_at: Optional[datetime] = None
    attachments: list[AttachmentSummary] = []
    reactions: list[ReactionSummary] = []
    reply_to: Optional[ReplyPreview] = None


class PullSummary(BaseModel):
    decrypted: int
    skipped: int
    reasons: list[str]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _require_identity(db: DbSession) -> Identity:
    identity = db.exec(select(Identity).limit(1)).first()
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="identity_not_initialized",
        )
    return identity


def _credentials(identity: Identity) -> RelayCredentials:
    return RelayCredentials(
        username=identity.username,
        signing_private_key=identity.signing_private_key,
        device_id=identity.device_id,
    )


def _contact_or_404(db: DbSession, username: str) -> Contact:
    """Return the *primary* (lowest-device-id) contact row for a username.

    Useful when a single anchor row is needed (e.g., to FK a Message
    into local history). For fan-out callers, use `_peer_contacts_or_404`
    instead — that returns every device row.
    """
    rows = _peer_contacts_or_404(db, username)
    return rows[0]


def _peer_contacts_or_404(db: DbSession, username: str) -> list[Contact]:
    """Return every device row for `username`, ordered by device_id."""
    rows = db.exec(
        select(Contact)
        .where(Contact.username == username)
        .order_by(Contact.device_id.asc())  # type: ignore[union-attr]
    ).all()
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="contact_not_found",
        )
    return list(rows)


def _peer_contact_for_device(
    db: DbSession, username: str, device_id: int
) -> Optional[Contact]:
    return db.exec(
        select(Contact)
        .where(Contact.username == username)
        .where(Contact.device_id == device_id)
    ).first()


def _ensure_own_sibling_contacts(
    db: DbSession, identity: Identity
) -> list[Contact]:
    """Return Contact rows representing the user's *other* devices.

    Multi-device self-fan-out treats each of the user's own remote
    devices as if it were a peer: a Contact row keyed on
    `(my_username, sibling_device_id)`. This helper enumerates the
    relay's `/bundles/{my_username}` listing, filters out our own
    `device_id`, and inserts/refreshes a Contact row per sibling so the
    rest of the send path (session lookup, X3DH bootstrap) reuses the
    existing peer code path unchanged.

    Failures contacting the relay are swallowed and logged: the local
    user can still talk to their peers even if the sibling discovery
    can't run right now.
    """
    try:
        bundles = relay_fetch_bundles(identity.username)
    except (RelayBundleNotFound, RelayUnavailable, RelayError) as error:
        log.info(
            "self-fan-out skipped (relay sibling lookup failed): %s", error
        )
        return []

    siblings: list[Contact] = []
    for bundle in bundles:
        if bundle.device_id == identity.device_id:
            continue
        existing = _peer_contact_for_device(
            db, identity.username, bundle.device_id
        )
        if existing is not None:
            if existing.identity_public_key != bundle.identity_public_key:
                # The sibling re-keyed under the same username — the
                # relay's signing-key gate guarantees this is still us,
                # but the X25519 identity material changed (fresh seed?
                # never expected today). Refuse to fan-out to a row we
                # don't recognize anymore.
                log.warning(
                    "sibling device %s identity_public_key changed; "
                    "skipping self-sync to that device",
                    bundle.device_id,
                )
                continue
            siblings.append(existing)
            continue
        contact = Contact(
            username=identity.username,
            device_id=bundle.device_id,
            display_name=identity.display_name,
            identity_public_key=bundle.identity_public_key,
        )
        db.add(contact)
        db.flush()
        siblings.append(contact)
    return siblings


def _associated_data(*, initiator_pub: bytes, responder_pub: bytes) -> bytes:
    return initiator_pub + responder_pub


def _reactions_for(
    db: DbSession, *, target_kind: str, client_message_id: Optional[str]
) -> list[ReactionSummary]:
    if not client_message_id:
        return []
    rows = db.exec(
        select(Reaction)
        .where(Reaction.target_kind == target_kind)
        .where(Reaction.client_message_id == client_message_id)
        .order_by(Reaction.created_at.asc())
    ).all()
    return [
        ReactionSummary(emoji=r.emoji, reactor_username=r.reactor_username)
        for r in rows
    ]


def _message_reply_preview(msg: Message) -> Optional[ReplyPreview]:
    if not (
        msg.reply_to_client_id
        and msg.reply_to_sender_username is not None
    ):
        return None
    return ReplyPreview(
        client_id=msg.reply_to_client_id,
        preview_body=msg.reply_to_preview or "",
        sender_username=msg.reply_to_sender_username,
    )


def _to_message_public(msg: Message, db: DbSession) -> MessagePublic:
    rows = db.exec(
        select(Attachment).where(Attachment.message_id == msg.id)
    ).all()
    return MessagePublic(
        id=msg.id,
        client_id=msg.client_id,
        direction=msg.direction,
        body="" if msg.deleted_at else msg.body,
        status=msg.status,
        created_at=msg.created_at,
        sent_at=msg.sent_at,
        received_at=msg.received_at,
        edited_at=msg.edited_at,
        deleted_at=msg.deleted_at,
        attachments=[]
        if msg.deleted_at
        else [
            AttachmentSummary(
                id=a.id, filename=a.filename, mime=a.mime, size=a.size
            )
            for a in rows
        ],
        reactions=_reactions_for(
            db, target_kind="1to1", client_message_id=msg.client_id
        ),
        reply_to=_message_reply_preview(msg),
    )


def _parse_reply_envelope(value: Any) -> dict[str, Optional[str]]:
    """Translate an envelope's `reply_to` payload into Message constructor kwargs.

    Returns a dict with `reply_to_client_id`, `reply_to_preview`,
    `reply_to_sender_username`. Tolerates a missing payload (all None)
    and silently ignores malformed fields rather than aborting the
    message receive — the message itself is still useful even if the
    quote metadata is unusable.
    """
    if not isinstance(value, dict):
        return {
            "reply_to_client_id": None,
            "reply_to_preview": None,
            "reply_to_sender_username": None,
        }
    cid = value.get("client_id")
    preview = value.get("preview_body")
    sender = value.get("sender_username")
    return {
        "reply_to_client_id": cid if isinstance(cid, str) else None,
        "reply_to_preview": preview if isinstance(preview, str) else None,
        "reply_to_sender_username": (
            sender if isinstance(sender, str) else None
        ),
    }


def _resolve_reply_target(
    db: DbSession, peer_username: str, reply_to_client_id: Optional[str]
) -> Optional[dict[str, str]]:
    """Validate the reply target and snapshot it for the envelope.

    Looks up a non-deleted Message in the local thread with `peer_username`
    by `client_id`. Returns a dict with `client_id`, `preview_body`
    (truncated), and `sender_username` ready to drop into the envelope.
    """
    if not reply_to_client_id:
        return None
    rows = db.exec(
        select(Contact).where(Contact.username == peer_username)
    ).all()
    contact_ids = [c.id for c in rows]
    if not contact_ids:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="reply_target_not_found",
        )
    target = db.exec(
        select(Message)
        .where(Message.contact_id.in_(contact_ids))  # type: ignore[union-attr]
        .where(Message.client_id == reply_to_client_id)
    ).first()
    if target is None or target.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="reply_target_not_found",
        )
    sender = _peer_or_self_sender_for(db, target)
    preview = (target.body or "")[:REPLY_PREVIEW_MAX]
    return {
        "client_id": reply_to_client_id,
        "preview_body": preview,
        "sender_username": sender,
    }


def _peer_or_self_sender_for(db: DbSession, msg: Message) -> str:
    """Return the username that authored `msg`.

    Outgoing rows are the local user; incoming rows are whatever
    Contact the row points at (one of the peer's devices, all sharing
    a username).
    """
    if msg.direction == "outgoing":
        identity = db.exec(select(Identity).limit(1)).first()
        if identity is not None:
            return identity.username
    contact = db.get(Contact, msg.contact_id)
    return contact.username if contact else "?"


def _resolve_outgoing_attachments(
    db: DbSession, attachment_ids: list[str]
) -> list[Attachment]:
    if not attachment_ids:
        return []
    out: list[Attachment] = []
    for attachment_id in attachment_ids:
        attachment = db.get(Attachment, attachment_id)
        if attachment is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"attachment_not_found:{attachment_id}",
            )
        if attachment.direction != "outgoing":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"attachment_not_outgoing:{attachment_id}",
            )
        if (
            attachment.message_id is not None
            or attachment.channel_message_id is not None
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"attachment_already_linked:{attachment_id}",
            )
        out.append(attachment)
    return out


def _envelope_attachments(attachments: list[Attachment]) -> list[dict[str, Any]]:
    return [
        {
            "blob_id": a.relay_blob_id,
            "aead_key_hex": a.aead_key.hex(),
            "filename": a.filename,
            "mime": a.mime,
            "size": a.size,
        }
        for a in attachments
    ]


def _persist_incoming_attachments(
    db: DbSession,
    message_id: Optional[str],
    channel_message_id: Optional[str],
    payload_attachments: Any,
) -> int:
    if not isinstance(payload_attachments, list):
        return 0
    persisted = 0
    for entry in payload_attachments:
        if not isinstance(entry, dict):
            continue
        try:
            blob_id = entry["blob_id"]
            aead_key = bytes.fromhex(entry["aead_key_hex"])
            filename = entry.get("filename") or "unnamed"
            mime = entry.get("mime") or "application/octet-stream"
            size = int(entry.get("size", 0))
        except (KeyError, ValueError, TypeError):
            continue
        if not isinstance(blob_id, str) or not blob_id:
            continue
        db.add(
            Attachment(
                message_id=message_id,
                channel_message_id=channel_message_id,
                direction="incoming",
                filename=filename,
                mime=mime,
                size=size,
                aead_key=aead_key,
                relay_blob_id=blob_id,
            )
        )
        persisted += 1
    return persisted


def _build_envelope(
    *,
    wire: WireMessage,
    x3dh_payload: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    envelope: dict[str, Any] = {
        "version": ENVELOPE_VERSION,
        "ratchet": {
            "ratchet_pub": wire.ratchet_pub.hex(),
            "previous_sending_chain_length": wire.previous_sending_chain_length,
            "sending_chain_length": wire.sending_chain_length,
            "ciphertext_b64": base64.b64encode(wire.ciphertext).decode("ascii"),
        },
    }
    if x3dh_payload is not None:
        envelope["x3dh"] = x3dh_payload
    return envelope


def _wire_from_envelope(envelope: dict[str, Any]) -> WireMessage:
    rat = envelope["ratchet"]
    return WireMessage(
        ratchet_pub=bytes.fromhex(rat["ratchet_pub"]),
        previous_sending_chain_length=rat["previous_sending_chain_length"],
        sending_chain_length=rat["sending_chain_length"],
        ciphertext=base64.b64decode(rat["ciphertext_b64"]),
    )


async def send_one_to_one_payload(
    db: DbSession,
    identity: Identity,
    contact: Contact,
    payload: bytes,
) -> None:
    """Encrypt + post a 1:1 envelope. Initial or subsequent depending on session state.

    Caller is responsible for any history persistence (Message,
    ChannelMessage) — this helper only handles the cryptographic
    transport layer, so it can be reused by both 1:1 user-message sends
    and channel-message fan-out.
    """
    session_row = db.exec(
        select(SessionRow).where(SessionRow.contact_id == contact.id)
    ).first()
    if session_row is None:
        await _send_initial_payload(db, identity, contact, payload)
    else:
        await _send_subsequent_payload(db, identity, contact, session_row, payload)


async def _send_initial_payload(
    db: DbSession,
    identity: Identity,
    contact: Contact,
    payload: bytes,
) -> None:
    try:
        bundle: FetchedBundle = relay_fetch_bundle(
            contact.username, device_id=contact.device_id
        )
    except RelayBundleNotFound as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="recipient_not_published_on_relay",
        ) from error
    except RelayUnavailable as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"relay_unreachable:{error}",
        ) from error
    except RelayError as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"relay_rejected:{error.status_code}",
        ) from error

    if bundle.identity_public_key != contact.identity_public_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="contact_identity_changed",
        )

    try:
        VerifyKey(bundle.signing_public_key).verify(
            bundle.signed_prekey.public_key,
            bundle.signed_prekey.signature,
        )
    except BadSignatureError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="signed_prekey_signature_invalid",
        ) from error

    opk_pub = bundle.one_time_prekey.public_key if bundle.one_time_prekey else None
    opk_id = bundle.one_time_prekey.key_id if bundle.one_time_prekey else None

    active = derive_active(
        own_identity_private=identity.identity_private_key,
        own_identity_public=identity.identity_public_key,
        contact_identity_public=bundle.identity_public_key,
        contact_signed_prekey_public=bundle.signed_prekey.public_key,
        contact_one_time_prekey_public=opk_pub,
        contact_one_time_prekey_id=opk_id,
    )

    associated_data = _associated_data(
        initiator_pub=identity.identity_public_key,
        responder_pub=bundle.identity_public_key,
    )

    start = await start_active(
        shared_secret=active.shared_secret,
        recipient_ratchet_pub=bundle.signed_prekey.public_key,
        plaintext=payload,
        associated_data=associated_data,
    )

    envelope = _build_envelope(
        wire=start.initial_message,
        x3dh_payload={
            "identity_public_key": identity.identity_public_key.hex(),
            "ephemeral_public_key": active.ephemeral_public_key.hex(),
            "used_one_time_prekey_id": active.used_one_time_prekey_id,
        },
    )

    _post_envelope(identity, contact, envelope)

    db.add(
        SessionRow(
            contact_id=contact.id,
            state=start.ratchet.serialize(),
            initiated_by_us=True,
        )
    )
    db.commit()


async def _send_subsequent_payload(
    db: DbSession,
    identity: Identity,
    contact: Contact,
    session_row: SessionRow,
    payload: bytes,
) -> None:
    ratchet = Ratchet.restore(session_row.state)
    if session_row.initiated_by_us:
        ad = _associated_data(
            initiator_pub=identity.identity_public_key,
            responder_pub=contact.identity_public_key,
        )
    else:
        ad = _associated_data(
            initiator_pub=contact.identity_public_key,
            responder_pub=identity.identity_public_key,
        )

    wire = await ratchet.encrypt(payload, ad)
    envelope = _build_envelope(wire=wire)

    _post_envelope(identity, contact, envelope)

    session_row.state = ratchet.serialize()
    session_row.updated_at = _utcnow()
    db.add(session_row)
    db.commit()


def _post_envelope(
    identity: Identity, contact: Contact, envelope: dict[str, Any]
) -> None:
    try:
        relay_post_message(
            to_username=contact.username,
            to_device_id=contact.device_id,
            envelope=envelope,
            auth=_credentials(identity),
        )
    except RelayRecipientUnknown as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="recipient_not_published_on_relay",
        ) from error
    except RelayUnauthorized as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"relay_unauthorized:{error}",
        ) from error
    except RelayUnavailable as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"relay_unreachable:{error}",
        ) from error
    except RelayError as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"relay_rejected:{error.status_code}",
        ) from error


async def _decrypt_initial_envelope(
    db: DbSession,
    identity: Identity,
    pending: PendingRelayMessage,
) -> Tuple[Optional[Contact], Optional[bytes], str]:
    """Decrypt an initial 1:1 envelope. Returns (contact, plaintext, reason).

    On success returns (contact, plaintext_bytes, ""). The caller is
    responsible for dispatching the plaintext (which is JSON-wrapped).
    On failure returns (None, None, reason). Side effects (Session row,
    auto-created Contact, OPK consumption) all happen here regardless of
    payload kind because they are part of the X3DH handshake itself.
    """
    envelope = pending.envelope
    x3dh = envelope.get("x3dh") or {}
    sender_ik_pub = bytes.fromhex(x3dh["identity_public_key"])
    ephemeral_pub = bytes.fromhex(x3dh["ephemeral_public_key"])
    opk_id = x3dh.get("used_one_time_prekey_id")

    opk_priv: Optional[bytes] = None
    opk_row: Optional[PreKey] = None
    if opk_id is not None:
        opk_row = db.exec(select(PreKey).where(PreKey.key_id == opk_id)).first()
        if opk_row is None or opk_row.consumed_at is not None:
            return None, None, f"opk_unavailable:{opk_id}"
        opk_priv = opk_row.private_key

    spk = db.exec(
        select(SignedPreKey).where(SignedPreKey.retired_at.is_(None))  # type: ignore[union-attr]
    ).first()
    if spk is None:
        return None, None, "signed_prekey_missing"

    shared_secret = derive_passive(
        own_identity_private=identity.identity_private_key,
        own_signed_prekey_private=spk.private_key,
        own_one_time_prekey_private=opk_priv,
        contact_identity_public=sender_ik_pub,
        contact_ephemeral_public=ephemeral_pub,
    )
    associated_data = _associated_data(
        initiator_pub=sender_ik_pub,
        responder_pub=identity.identity_public_key,
    )

    wire = _wire_from_envelope(envelope)
    try:
        ratchet, plaintext = await start_passive(
            shared_secret=shared_secret,
            own_ratchet_priv=spk.private_key,
            initial_message=wire,
            associated_data=associated_data,
        )
    except Exception as error:  # pragma: no cover - defensive
        log.warning("start_passive failed for %s: %s", pending.from_username, error)
        return None, None, f"start_passive_failed:{type(error).__name__}"

    contact = _peer_contact_for_device(
        db, pending.from_username, pending.from_device_id
    )
    if contact is None:
        contact = Contact(
            username=pending.from_username,
            device_id=pending.from_device_id,
            display_name=pending.from_username,
            identity_public_key=sender_ik_pub,
        )
        db.add(contact)
        db.flush()
    elif contact.identity_public_key != sender_ik_pub:
        return None, None, f"identity_mismatch:{pending.from_username}"

    existing_session = db.exec(
        select(SessionRow).where(SessionRow.contact_id == contact.id)
    ).first()
    if existing_session is not None:
        existing_session.state = ratchet.serialize()
        existing_session.initiated_by_us = False
        existing_session.updated_at = _utcnow()
        db.add(existing_session)
    else:
        db.add(
            SessionRow(
                contact_id=contact.id,
                state=ratchet.serialize(),
                initiated_by_us=False,
            )
        )

    if opk_row is not None:
        opk_row.consumed_at = _utcnow()
        db.add(opk_row)

    return contact, plaintext, ""


async def _decrypt_subsequent_envelope(
    db: DbSession,
    identity: Identity,
    pending: PendingRelayMessage,
) -> Tuple[Optional[Contact], Optional[bytes], str]:
    contact = _peer_contact_for_device(
        db, pending.from_username, pending.from_device_id
    )
    if contact is None:
        return None, None, f"unknown_sender:{pending.from_username}"

    session_row = db.exec(
        select(SessionRow).where(SessionRow.contact_id == contact.id)
    ).first()
    if session_row is None:
        return None, None, f"no_session_for:{pending.from_username}"

    ratchet = Ratchet.restore(session_row.state)
    if session_row.initiated_by_us:
        ad = _associated_data(
            initiator_pub=identity.identity_public_key,
            responder_pub=contact.identity_public_key,
        )
    else:
        ad = _associated_data(
            initiator_pub=contact.identity_public_key,
            responder_pub=identity.identity_public_key,
        )

    wire = _wire_from_envelope(pending.envelope)
    try:
        plaintext = await ratchet.decrypt(wire, ad)
    except Exception as error:  # noqa: BLE001 - we surface the failure reason
        log.warning("decrypt failed from %s: %s", pending.from_username, error)
        return None, None, f"decrypt_failed:{type(error).__name__}"

    session_row.state = ratchet.serialize()
    session_row.updated_at = _utcnow()
    db.add(session_row)

    return contact, plaintext, ""


# ── JSON envelope dispatch ──────────────────────────────────────────────────


def _dispatch_decrypted_payload(
    db: DbSession,
    identity: Identity,
    contact: Contact,
    plaintext_bytes: bytes,
    received_at: datetime,
) -> str:
    """Parse the JSON wrapper around the 1:1 plaintext and route by kind.

    Plaintext that does not parse as JSON or lacks `kind` is treated as
    a legacy user_message body for backward compatibility.
    """
    try:
        text = plaintext_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return "decode_failed"

    decoded: Optional[Any] = None
    try:
        decoded = json.loads(text)
    except json.JSONDecodeError:
        decoded = None

    if isinstance(decoded, dict) and isinstance(decoded.get("kind"), str):
        kind = decoded["kind"]
        if kind == KIND_USER_MESSAGE:
            body = decoded.get("body")
            if not isinstance(body, str):
                return "user_message_missing_body"
            client_id = decoded.get("client_id") if isinstance(
                decoded.get("client_id"), str
            ) else None
            reply_fields = _parse_reply_envelope(decoded.get("reply_to"))
            message = Message(
                contact_id=contact.id,
                client_id=client_id,
                direction="incoming",
                body=body,
                status="received",
                received_at=received_at,
                **reply_fields,
            )
            db.add(message)
            db.flush()
            _persist_incoming_attachments(
                db,
                message_id=message.id,
                channel_message_id=None,
                payload_attachments=decoded.get("attachments"),
            )
            return ""
        if kind == KIND_SKDM:
            return _process_skdm(db, identity, contact, decoded)
        if kind == KIND_CHANNEL_MESSAGE:
            return _process_channel_message(
                db, identity, contact, decoded, received_at
            )
        if kind == KIND_SELF_SYNC_MESSAGE:
            return _process_self_sync_message(
                db, identity, contact, decoded, received_at
            )
        if kind == KIND_EDIT_USER_MESSAGE:
            return _process_edit_user_message(db, identity, contact, decoded)
        if kind == KIND_DELETE_USER_MESSAGE:
            return _process_delete_user_message(db, identity, contact, decoded)
        if kind == KIND_EDIT_CHANNEL_MESSAGE:
            return _process_edit_channel_message(db, identity, contact, decoded)
        if kind == KIND_DELETE_CHANNEL_MESSAGE:
            return _process_delete_channel_message(
                db, identity, contact, decoded
            )
        if kind == KIND_REACTION:
            return _process_reaction(db, identity, contact, decoded)
        if kind == KIND_HISTORY_SYNC_OFFER:
            return _process_history_sync_offer(db, identity, contact, decoded)
        return f"unknown_envelope_kind:{kind}"

    # Legacy plain text — accept as a user message.
    db.add(
        Message(
            contact_id=contact.id,
            direction="incoming",
            body=text,
            status="received",
            received_at=received_at,
        )
    )
    return ""


def _process_skdm(
    db: DbSession,
    identity: Identity,
    contact: Contact,
    payload: dict[str, Any],
) -> str:
    workspace_id = payload.get("workspace_id")
    workspace_name = payload.get("workspace_name") or "Sin nombre"
    workspace_owner = payload.get("workspace_owner_username")
    channel_id = payload.get("channel_id")
    channel_name = payload.get("channel_name") or "general"
    distribution = payload.get("distribution")

    if not (
        isinstance(workspace_id, str)
        and isinstance(channel_id, str)
        and isinstance(workspace_owner, str)
        and isinstance(distribution, dict)
    ):
        return "skdm_missing_fields"

    try:
        skd = SenderKeyDistribution.from_dict(distribution)
    except (KeyError, ValueError, TypeError):
        return "skdm_invalid_distribution"

    workspace = db.get(Workspace, workspace_id)
    if workspace is None:
        workspace = Workspace(
            id=workspace_id,
            name=workspace_name,
            owner_username=workspace_owner,
        )
        db.add(workspace)
        db.flush()

    _ensure_workspace_member(db, workspace_id, identity.username, role="member")
    _ensure_workspace_member(
        db, workspace_id, workspace_owner, role="owner"
    )
    if contact.username != workspace_owner:
        _ensure_workspace_member(
            db, workspace_id, contact.username, role="member"
        )

    channel = db.get(Channel, channel_id)
    if channel is None:
        channel = Channel(
            id=channel_id,
            workspace_id=workspace_id,
            name=channel_name,
            created_by_username=contact.username,
        )
        db.add(channel)
        db.flush()

    _ensure_channel_member(db, channel_id, identity.username)
    _ensure_channel_member(db, channel_id, contact.username)
    if workspace_owner not in (identity.username, contact.username):
        _ensure_channel_member(db, channel_id, workspace_owner)

    existing = db.exec(
        select(PeerChannelKey).where(
            PeerChannelKey.channel_id == channel_id,
            PeerChannelKey.sender_username == contact.username,
            PeerChannelKey.distribution_id == skd.distribution_id,
        )
    ).first()
    if existing is None:
        receiver_state = receiver_from_distribution(skd)
        db.add(
            PeerChannelKey(
                channel_id=channel_id,
                sender_username=contact.username,
                distribution_id=skd.distribution_id,
                state_json=json.dumps(receiver_state.to_dict()).encode("utf-8"),
            )
        )
    return ""


def _process_channel_message(
    db: DbSession,
    identity: Identity,
    contact: Contact,
    payload: dict[str, Any],
    received_at: datetime,
) -> str:
    channel_id = payload.get("channel_id")
    ciphertext_dict = payload.get("ciphertext")
    if not (isinstance(channel_id, str) and isinstance(ciphertext_dict, dict)):
        return "channel_message_missing_fields"

    try:
        ciphertext = GroupCiphertext.from_dict(ciphertext_dict)
    except (KeyError, ValueError, TypeError):
        return "channel_message_invalid_ciphertext"

    channel = db.get(Channel, channel_id)
    if channel is None:
        return f"unknown_channel:{channel_id}"

    pck = db.exec(
        select(PeerChannelKey).where(
            PeerChannelKey.channel_id == channel_id,
            PeerChannelKey.sender_username == contact.username,
            PeerChannelKey.distribution_id == ciphertext.distribution_id,
        )
    ).first()
    if pck is None:
        return f"missing_sender_key:{contact.username}:{ciphertext.distribution_id.hex()}"

    receiver_state = ReceiverState.from_dict(
        json.loads(pck.state_json.decode("utf-8"))
    )
    associated_data = _channel_associated_data(channel_id, contact.username)

    try:
        plaintext = decrypt_group(receiver_state, ciphertext, associated_data)
    except (
        GroupAuthenticationFailed,
        GroupDecryptionFailed,
        GroupKeyUnavailable,
        GroupOutOfOrder,
    ) as error:
        log.warning("group decrypt failed: %s", error)
        return f"group_decrypt_failed:{type(error).__name__}"

    pck.state_json = json.dumps(receiver_state.to_dict()).encode("utf-8")
    pck.updated_at = _utcnow()
    db.add(pck)

    body_text = plaintext.decode("utf-8", errors="replace")
    attachments_payload: Optional[list[Any]] = None
    inner_client_id: Optional[str] = None
    inner_reply_fields: dict[str, Optional[str]] = {
        "reply_to_client_id": None,
        "reply_to_preview": None,
        "reply_to_sender_username": None,
    }
    try:
        decoded_inner = json.loads(body_text)
    except json.JSONDecodeError:
        decoded_inner = None
    if isinstance(decoded_inner, dict) and "body" in decoded_inner:
        body_text = decoded_inner.get("body") or ""
        attachments_payload = decoded_inner.get("attachments")
        if isinstance(decoded_inner.get("client_id"), str):
            inner_client_id = decoded_inner["client_id"]
        inner_reply_fields = _parse_reply_envelope(
            decoded_inner.get("reply_to")
        )

    # Multi-device self-sync: when the channel ciphertext came from one
    # of our own siblings (its 1:1 envelope was signed by `me`), the
    # message is something WE sent on another device. Persist as
    # `outgoing` so all of the user's machines show the same authorship
    # for their own channel messages.
    is_from_self = contact.username == identity.username
    direction = "outgoing" if is_from_self else "incoming"

    channel_message = ChannelMessage(
        channel_id=channel_id,
        client_id=inner_client_id,
        sender_username=contact.username,
        direction=direction,
        body=body_text,
        distribution_id=ciphertext.distribution_id,
        iteration=ciphertext.iteration,
        sent_at=received_at if is_from_self else None,
        received_at=None if is_from_self else received_at,
        **inner_reply_fields,
    )
    db.add(channel_message)
    db.flush()

    _persist_incoming_attachments(
        db,
        message_id=None,
        channel_message_id=channel_message.id,
        payload_attachments=attachments_payload,
    )
    return ""


def _process_self_sync_message(
    db: DbSession,
    identity: Identity,
    contact: Contact,
    payload: dict[str, Any],
    received_at: datetime,
) -> str:
    """Land a `self_sync_message` from another own device as outgoing history.

    The sender is one of the local user's *other* devices (verified by
    the relay's cross-device signing-key gate plus the established
    Double Ratchet session). The plaintext carries the `to_username`
    that the sibling device sent the original message to; we anchor the
    new local Message row on whichever Contact row we already have for
    that username so the user's history shows the same conversation
    threading on every device.
    """
    if contact.username != identity.username:
        # Defense-in-depth: a peer should never legitimately send us a
        # self_sync envelope. The relay's signing-key gate already
        # prevents Eve from posing as one of our devices, but we double
        # check the per-session sender identity.
        return f"self_sync_from_non_self:{contact.username}"

    to_username = payload.get("to_username")
    body = payload.get("body")
    if not isinstance(to_username, str) or not isinstance(body, str):
        return "self_sync_missing_fields"

    target = db.exec(
        select(Contact)
        .where(Contact.username == to_username)
        .order_by(Contact.device_id.asc())  # type: ignore[union-attr]
    ).first()
    if target is None:
        # We don't know that peer locally yet — drop the self-sync
        # rather than silently fabricating contact metadata. Once the
        # user adds the peer on this device, future messages will sync
        # normally.
        return f"self_sync_unknown_peer:{to_username}"

    client_id = (
        payload["client_id"]
        if isinstance(payload.get("client_id"), str)
        else None
    )
    reply_fields = _parse_reply_envelope(payload.get("reply_to"))
    message = Message(
        contact_id=target.id,
        client_id=client_id,
        direction="outgoing",
        body=body,
        status="sent",
        sent_at=received_at,
        **reply_fields,
    )
    db.add(message)
    db.flush()
    _persist_incoming_attachments(
        db,
        message_id=message.id,
        channel_message_id=None,
        payload_attachments=payload.get("attachments"),
    )
    return ""


# ── Receive-side handlers for edit / delete / reaction envelopes ────────────


def _process_edit_user_message(
    db: DbSession,
    identity: Identity,
    contact: Contact,
    payload: dict[str, Any],
) -> str:
    """Apply an `edit_user_message` envelope to the matching local row.

    Authorization: only the original author can edit. The envelope
    arrived through `contact`'s 1:1 session (peer or sibling), so the
    receiver finds rows whose `Message.contact.username == contact.username`
    AND `direction='incoming'` (peer edits) OR rows whose
    `direction='outgoing'` AND `contact.username == identity.username`
    (own sibling syncs an edit). Anything else is silently ignored.
    """
    client_id = payload.get("client_id")
    new_body = payload.get("body")
    if not isinstance(client_id, str) or not isinstance(new_body, str):
        return "edit_missing_fields"

    rows = db.exec(
        select(Message)
        .join(Contact, Contact.id == Message.contact_id)
        .where(Message.client_id == client_id)
        .where(Contact.username == contact.username)
    ).all()
    if not rows:
        return f"edit_unknown_message:{client_id}"

    expected_direction = (
        "outgoing" if contact.username == identity.username else "incoming"
    )
    updated_any = False
    for row in rows:
        if row.direction != expected_direction:
            continue
        if row.deleted_at is not None:
            continue
        row.body = new_body
        row.edited_at = _utcnow()
        db.add(row)
        updated_any = True
    if not updated_any:
        return f"edit_not_authorized:{client_id}"
    return ""


def _process_delete_user_message(
    db: DbSession,
    identity: Identity,
    contact: Contact,
    payload: dict[str, Any],
) -> str:
    client_id = payload.get("client_id")
    if not isinstance(client_id, str):
        return "delete_missing_fields"

    rows = db.exec(
        select(Message)
        .join(Contact, Contact.id == Message.contact_id)
        .where(Message.client_id == client_id)
        .where(Contact.username == contact.username)
    ).all()
    if not rows:
        return f"delete_unknown_message:{client_id}"

    expected_direction = (
        "outgoing" if contact.username == identity.username else "incoming"
    )
    updated_any = False
    for row in rows:
        if row.direction != expected_direction:
            continue
        if row.deleted_at is not None:
            continue
        row.body = ""
        row.deleted_at = _utcnow()
        db.add(row)
        # Drop attachments tied to this message — sender did the same.
        for att in db.exec(
            select(Attachment).where(Attachment.message_id == row.id)
        ).all():
            db.delete(att)
        updated_any = True
    if not updated_any:
        return f"delete_not_authorized:{client_id}"
    return ""


def _process_edit_channel_message(
    db: DbSession,
    identity: Identity,
    contact: Contact,
    payload: dict[str, Any],
) -> str:
    client_id = payload.get("client_id")
    new_body = payload.get("body")
    if not isinstance(client_id, str) or not isinstance(new_body, str):
        return "edit_channel_missing_fields"

    rows = db.exec(
        select(ChannelMessage)
        .where(ChannelMessage.client_id == client_id)
        .where(ChannelMessage.sender_username == contact.username)
    ).all()
    if not rows:
        return f"edit_channel_unknown_message:{client_id}"

    for row in rows:
        if row.deleted_at is not None:
            continue
        row.body = new_body
        row.edited_at = _utcnow()
        db.add(row)
    return ""


def _process_delete_channel_message(
    db: DbSession,
    identity: Identity,
    contact: Contact,
    payload: dict[str, Any],
) -> str:
    client_id = payload.get("client_id")
    if not isinstance(client_id, str):
        return "delete_channel_missing_fields"

    rows = db.exec(
        select(ChannelMessage)
        .where(ChannelMessage.client_id == client_id)
        .where(ChannelMessage.sender_username == contact.username)
    ).all()
    if not rows:
        return f"delete_channel_unknown_message:{client_id}"

    for row in rows:
        if row.deleted_at is not None:
            continue
        row.body = ""
        row.deleted_at = _utcnow()
        db.add(row)
        for att in db.exec(
            select(Attachment).where(Attachment.channel_message_id == row.id)
        ).all():
            db.delete(att)
    return ""


def _process_reaction(
    db: DbSession,
    identity: Identity,
    contact: Contact,
    payload: dict[str, Any],
) -> str:
    target_kind = payload.get("target_kind")
    client_message_id = payload.get("client_message_id")
    emoji = payload.get("emoji")
    action = payload.get("action")
    if (
        target_kind not in ("1to1", "channel")
        or not isinstance(client_message_id, str)
        or not isinstance(emoji, str)
        or action not in ("add", "remove")
    ):
        return "reaction_missing_fields"

    # The reactor is the asserting sender of the 1:1 envelope; for
    # peer-sent reactions that is the peer's username; for sibling
    # self-syncs of our own reactions that is our own username (so the
    # receiver re-applies our reaction locally).
    reactor_username = contact.username

    if action == "add":
        _upsert_reaction(
            db,
            target_kind=target_kind,
            client_message_id=client_message_id,
            reactor_username=reactor_username,
            emoji=emoji,
        )
    else:
        _remove_reaction(
            db,
            target_kind=target_kind,
            client_message_id=client_message_id,
            reactor_username=reactor_username,
            emoji=emoji,
        )
    return ""


def _process_history_sync_offer(
    db: DbSession,
    identity: Identity,
    contact: Contact,
    payload: dict[str, Any],
) -> str:
    """Pull + decrypt + merge an encrypted backup offered by a sibling.

    Authorization: only an envelope coming through our *own* sibling's
    1:1 session is honored — the relay's cross-device signing-key gate
    plus the established Double Ratchet session collectively prove the
    sender holds the same seed we do, which is also the key required
    to decrypt the offered blob.
    """
    if contact.username != identity.username:
        return f"history_sync_from_non_self:{contact.username}"

    blob_id = payload.get("blob_id")
    if not isinstance(blob_id, str):
        return "history_sync_missing_blob_id"

    from app.models import HistorySyncImport

    already = db.exec(
        select(HistorySyncImport).where(
            HistorySyncImport.blob_id == blob_id
        )
    ).first()
    if already is not None:
        return ""

    if not identity.seed:
        return "history_sync_no_seed"

    from app.relay_client import (
        RelayBundleNotFound,
        RelayError,
        RelayUnauthorized,
        RelayUnavailable,
        download_blob as relay_download_blob,
    )

    try:
        encrypted = relay_download_blob(blob_id, _credentials(identity))
    except (
        RelayBundleNotFound,
        RelayUnauthorized,
        RelayUnavailable,
        RelayError,
    ) as error:
        log.info("history_sync blob fetch failed for %s: %s", blob_id, error)
        return f"history_sync_blob_fetch_failed:{type(error).__name__}"

    from app.routers.backup import apply_encrypted_archive

    try:
        apply_encrypted_archive(db, encrypted, identity.seed)
    except HTTPException as error:
        log.info(
            "history_sync apply failed for %s: %s",
            blob_id,
            getattr(error, "detail", error),
        )
        return f"history_sync_apply_failed:{getattr(error, 'detail', 'error')}"
    except Exception as error:  # noqa: BLE001 — defensive
        log.warning("history_sync unexpected failure: %s", error)
        return f"history_sync_unexpected:{type(error).__name__}"

    db.add(
        HistorySyncImport(
            blob_id=blob_id,
            source_username=contact.username,
            source_device_id=contact.device_id,
        )
    )
    return ""


def _ensure_workspace_member(
    db: DbSession, workspace_id: str, username: str, *, role: str
) -> None:
    existing = db.exec(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.username == username,
        )
    ).first()
    if existing is None:
        db.add(
            WorkspaceMember(
                workspace_id=workspace_id, username=username, role=role
            )
        )


def _ensure_channel_member(
    db: DbSession, channel_id: str, username: str
) -> None:
    existing = db.exec(
        select(ChannelMember).where(
            ChannelMember.channel_id == channel_id,
            ChannelMember.username == username,
        )
    ).first()
    if existing is None:
        db.add(ChannelMember(channel_id=channel_id, username=username))


def _channel_associated_data(channel_id: str, sender_username: str) -> bytes:
    return f"channel:{channel_id}:{sender_username}".encode("utf-8")


@router.get("/{username}/messages", response_model=list[MessagePublic])
def list_messages(
    username: str,
    db: DbSession = Depends(get_session),
) -> list[MessagePublic]:
    contacts = _peer_contacts_or_404(db, username)
    contact_ids = [c.id for c in contacts]
    rows = db.exec(
        select(Message)
        .where(Message.contact_id.in_(contact_ids))  # type: ignore[union-attr]
        .order_by(Message.created_at.asc())
    ).all()
    return [_to_message_public(m, db) for m in rows]


@router.post(
    "/{username}/messages",
    response_model=MessagePublic,
    status_code=status.HTTP_201_CREATED,
)
async def send_message(
    username: str,
    payload: SendMessageRequest,
    db: DbSession = Depends(get_session),
) -> MessagePublic:
    identity = _require_identity(db)
    peers = _peer_contacts_or_404(db, username)

    if not payload.body.strip() and not payload.attachment_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="body_or_attachments_required",
        )

    attachments = _resolve_outgoing_attachments(db, payload.attachment_ids)

    # Reply target: only allow replying to a message the local user
    # already has in this conversation's history. Snapshot a truncated
    # body so the receiver can render the quote even if the original
    # never reached their device.
    reply_snapshot = _resolve_reply_target(
        db, username, payload.reply_to_client_id
    )

    # Cross-device handle: every receiving device anchors the same
    # logical message on the same `client_id`, so future edit / delete /
    # reaction envelopes can target it on every machine.
    client_id = _uuid.uuid4().hex
    envelope_attachments = _envelope_attachments(attachments)
    envelope_body: dict[str, Any] = {
        "kind": KIND_USER_MESSAGE,
        "client_id": client_id,
        "body": payload.body,
        "attachments": envelope_attachments,
    }
    if reply_snapshot is not None:
        envelope_body["reply_to"] = reply_snapshot
    wrapped = json.dumps(envelope_body).encode("utf-8")

    # Fan out independently to every peer device. Each device has its
    # own session and its own ratchet state, so a transient relay error
    # against one device must not abort the others. The first
    # non-recoverable HTTP error still propagates so the UI surfaces
    # something meaningful — multi-device retry is a follow-up.
    for peer in peers:
        await send_one_to_one_payload(db, identity, peer, wrapped)

    # Self-fan-out: ship a parallel `self_sync_message` to every other
    # device of the local user, so the user's other machines see this
    # outgoing message in their local history. The envelope carries
    # the original `to_username` so the receiver can anchor the
    # plaintext on the right peer conversation. Best-effort: failures
    # contacting siblings do not block the primary peer send.
    siblings = _ensure_own_sibling_contacts(db, identity)
    if siblings:
        self_sync_obj: dict[str, Any] = {
            "kind": KIND_SELF_SYNC_MESSAGE,
            "client_id": client_id,
            "to_username": username,
            "body": payload.body,
            "attachments": envelope_attachments,
        }
        if reply_snapshot is not None:
            self_sync_obj["reply_to"] = reply_snapshot
        self_sync_payload = json.dumps(self_sync_obj).encode("utf-8")
        for sibling in siblings:
            try:
                await send_one_to_one_payload(
                    db, identity, sibling, self_sync_payload
                )
            except HTTPException as error:
                log.info(
                    "self-sync to own device %s failed: %s",
                    sibling.device_id,
                    getattr(error, "detail", error),
                )

    # Anchor the local history row on the canonical (lowest-device-id)
    # contact so the user sees one entry regardless of fan-out width.
    primary = peers[0]
    now = _utcnow()
    message = Message(
        contact_id=primary.id,
        client_id=client_id,
        direction="outgoing",
        body=payload.body,
        status="sent",
        sent_at=now,
        reply_to_client_id=reply_snapshot["client_id"] if reply_snapshot else None,
        reply_to_preview=reply_snapshot["preview_body"] if reply_snapshot else None,
        reply_to_sender_username=(
            reply_snapshot["sender_username"] if reply_snapshot else None
        ),
    )
    db.add(message)
    db.flush()

    for attachment in attachments:
        attachment.message_id = message.id
        db.add(attachment)

    db.commit()
    db.refresh(message)
    publish_messages_changed(scope="1to1", contact_username=username)
    return _to_message_public(message, db)


# ── Edit / delete / reaction send-side ──────────────────────────────────────


class EditMessageRequest(BaseModel):
    body: str = Field(min_length=1, max_length=8192)


class ReactionRequest(BaseModel):
    emoji: str = Field(min_length=1, max_length=32)


async def _fan_out_to_peer_and_siblings(
    db: DbSession,
    identity: Identity,
    peer_username: str,
    payload_obj: dict[str, Any],
) -> None:
    """Encrypt + push `payload_obj` (already a dict) to every peer device
    and every own sibling device. Used by edit / delete / reaction.

    Failures contacting siblings are logged and swallowed — the primary
    fan-out (to the actual peer the conversation is with) still applies
    its existing HTTP-error mapping to the caller.
    """
    peers = _peer_contacts_or_404(db, peer_username)
    payload_bytes = json.dumps(payload_obj).encode("utf-8")

    for peer in peers:
        await send_one_to_one_payload(db, identity, peer, payload_bytes)

    siblings = _ensure_own_sibling_contacts(db, identity)
    for sibling in siblings:
        try:
            await send_one_to_one_payload(db, identity, sibling, payload_bytes)
        except HTTPException as error:
            log.info(
                "self-sync mutate to own device %s failed: %s",
                sibling.device_id,
                getattr(error, "detail", error),
            )


def _own_outgoing_message_or_403(
    db: DbSession, contact_username: str, client_id: str
) -> Message:
    """Look up a message we authored that is currently editable.

    The route guards apply:
      - the row must exist locally with the given `client_id`;
      - it must be `direction='outgoing'` (we don't edit incoming);
      - it must not already be soft-deleted.
    """
    contacts = _peer_contacts_or_404(db, contact_username)
    contact_ids = [c.id for c in contacts]
    row = db.exec(
        select(Message)
        .where(Message.contact_id.in_(contact_ids))  # type: ignore[union-attr]
        .where(Message.client_id == client_id)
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


@router.patch(
    "/{username}/messages/{client_id}",
    response_model=MessagePublic,
)
async def edit_message(
    username: str,
    client_id: str,
    payload: EditMessageRequest,
    db: DbSession = Depends(get_session),
) -> MessagePublic:
    identity = _require_identity(db)
    row = _own_outgoing_message_or_403(db, username, client_id)

    new_body = payload.body
    await _fan_out_to_peer_and_siblings(
        db,
        identity,
        username,
        {
            "kind": KIND_EDIT_USER_MESSAGE,
            "client_id": client_id,
            "body": new_body,
        },
    )

    row.body = new_body
    row.edited_at = _utcnow()
    db.add(row)
    db.commit()
    db.refresh(row)
    publish_messages_changed(scope="1to1", contact_username=username)
    return _to_message_public(row, db)


@router.delete(
    "/{username}/messages/{client_id}",
    response_model=MessagePublic,
)
async def delete_message(
    username: str,
    client_id: str,
    db: DbSession = Depends(get_session),
) -> MessagePublic:
    identity = _require_identity(db)
    row = _own_outgoing_message_or_403(db, username, client_id)

    await _fan_out_to_peer_and_siblings(
        db,
        identity,
        username,
        {
            "kind": KIND_DELETE_USER_MESSAGE,
            "client_id": client_id,
        },
    )

    row.deleted_at = _utcnow()
    row.body = ""
    db.add(row)
    # Drop attachments tied to this message — the recipient does the
    # same on receive, so the local view stays consistent.
    db.exec(
        select(Attachment).where(Attachment.message_id == row.id)
    ).all()
    for att in db.exec(
        select(Attachment).where(Attachment.message_id == row.id)
    ).all():
        db.delete(att)
    db.commit()
    db.refresh(row)
    publish_messages_changed(scope="1to1", contact_username=username)
    return _to_message_public(row, db)


@router.post(
    "/{username}/messages/{client_id}/reactions",
    response_model=MessagePublic,
)
async def add_reaction(
    username: str,
    client_id: str,
    payload: ReactionRequest,
    db: DbSession = Depends(get_session),
) -> MessagePublic:
    identity = _require_identity(db)
    contacts = _peer_contacts_or_404(db, username)
    contact_ids = [c.id for c in contacts]
    row = db.exec(
        select(Message)
        .where(Message.contact_id.in_(contact_ids))  # type: ignore[union-attr]
        .where(Message.client_id == client_id)
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="message_not_found",
        )

    await _fan_out_to_peer_and_siblings(
        db,
        identity,
        username,
        {
            "kind": KIND_REACTION,
            "target_kind": "1to1",
            "client_message_id": client_id,
            "emoji": payload.emoji,
            "action": "add",
        },
    )

    _upsert_reaction(
        db,
        target_kind="1to1",
        client_message_id=client_id,
        reactor_username=identity.username,
        emoji=payload.emoji,
    )
    db.commit()
    db.refresh(row)
    publish_messages_changed(scope="1to1", contact_username=username)
    return _to_message_public(row, db)


@router.delete(
    "/{username}/messages/{client_id}/reactions/{emoji}",
    response_model=MessagePublic,
)
async def remove_reaction(
    username: str,
    client_id: str,
    emoji: str,
    db: DbSession = Depends(get_session),
) -> MessagePublic:
    identity = _require_identity(db)
    contacts = _peer_contacts_or_404(db, username)
    contact_ids = [c.id for c in contacts]
    row = db.exec(
        select(Message)
        .where(Message.contact_id.in_(contact_ids))  # type: ignore[union-attr]
        .where(Message.client_id == client_id)
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="message_not_found",
        )

    await _fan_out_to_peer_and_siblings(
        db,
        identity,
        username,
        {
            "kind": KIND_REACTION,
            "target_kind": "1to1",
            "client_message_id": client_id,
            "emoji": emoji,
            "action": "remove",
        },
    )

    _remove_reaction(
        db,
        target_kind="1to1",
        client_message_id=client_id,
        reactor_username=identity.username,
        emoji=emoji,
    )
    db.commit()
    db.refresh(row)
    publish_messages_changed(scope="1to1", contact_username=username)
    return _to_message_public(row, db)


def _upsert_reaction(
    db: DbSession,
    *,
    target_kind: str,
    client_message_id: str,
    reactor_username: str,
    emoji: str,
) -> None:
    existing = db.exec(
        select(Reaction)
        .where(Reaction.target_kind == target_kind)
        .where(Reaction.client_message_id == client_message_id)
        .where(Reaction.reactor_username == reactor_username)
        .where(Reaction.emoji == emoji)
    ).first()
    if existing is not None:
        return
    db.add(
        Reaction(
            target_kind=target_kind,
            client_message_id=client_message_id,
            reactor_username=reactor_username,
            emoji=emoji,
        )
    )


def _remove_reaction(
    db: DbSession,
    *,
    target_kind: str,
    client_message_id: str,
    reactor_username: str,
    emoji: str,
) -> None:
    row = db.exec(
        select(Reaction)
        .where(Reaction.target_kind == target_kind)
        .where(Reaction.client_message_id == client_message_id)
        .where(Reaction.reactor_username == reactor_username)
        .where(Reaction.emoji == emoji)
    ).first()
    if row is not None:
        db.delete(row)


async def drain_pending_envelopes(
    db: DbSession, identity: Identity
) -> PullSummary:
    """Drain the relay's queue for `identity` into local plaintext history.

    Shared by the HTTP `POST /api/conversations/pull` endpoint and the
    WebSocket push consumer (`relay_ws_client.run_push_consumer`). The
    HTTP wrapper translates relay errors into FastAPI HTTPExceptions; the
    push consumer logs them and waits for the next nudge.
    """
    pending = relay_pull_pending(_credentials(identity))

    decrypted = 0
    skipped = 0
    reasons: list[str] = []
    for item in pending:
        envelope = item.envelope
        if envelope.get("x3dh"):
            contact, plaintext, reason = await _decrypt_initial_envelope(
                db, identity, item
            )
        else:
            contact, plaintext, reason = await _decrypt_subsequent_envelope(
                db, identity, item
            )
        if reason or contact is None or plaintext is None:
            skipped += 1
            reasons.append(reason or "decrypt_unknown_failure")
            continue
        dispatch_reason = _dispatch_decrypted_payload(
            db, identity, contact, plaintext, item.received_at
        )
        if dispatch_reason:
            skipped += 1
            reasons.append(dispatch_reason)
        else:
            decrypted += 1
    db.commit()

    if decrypted > 0:
        publish_messages_changed(scope="any")

    return PullSummary(decrypted=decrypted, skipped=skipped, reasons=reasons)


@router.post("/pull", response_model=PullSummary)
async def pull_messages(
    db: DbSession = Depends(get_session),
) -> PullSummary:
    identity = _require_identity(db)

    try:
        return await drain_pending_envelopes(db, identity)
    except RelayBundleNotFound as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="own_bundle_not_published",
        ) from error
    except RelayUnauthorized as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"relay_unauthorized:{error}",
        ) from error
    except RelayUnavailable as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"relay_unreachable:{error}",
        ) from error
    except RelayError as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"relay_rejected:{error.status_code}",
        ) from error


# ── Server-Sent Events stream for the frontend ──────────────────────────────


@router.get("/stream")
async def stream_events(request: Request) -> StreamingResponse:
    """Long-lived Server-Sent Events stream for the local frontend.

    Whenever the local DB acquires new plaintext rows (via the WS push
    consumer's drain, or via a send-side commit), the bus publishes a
    `messages_changed` event and any open EventSource forwards it as
    an SSE frame. Clients can react by re-fetching the visible view —
    no polling required.

    Emits an initial `ready` event so the frontend can detect the
    stream is open without waiting for activity, and a periodic
    comment line as keep-alive so middleboxes don't time the
    connection out during quiet periods.
    """
    import asyncio as _asyncio

    queue = await local_event_bus.subscribe()

    async def event_gen():
        try:
            yield "event: ready\ndata: {}\n\n"
            keepalive_seconds = 15.0
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await _asyncio.wait_for(
                        queue.get(), timeout=keepalive_seconds
                    )
                except _asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                yield f"data: {json.dumps(event)}\n\n"
        finally:
            await local_event_bus.unsubscribe(queue)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
