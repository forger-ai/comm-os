"""Conversation send + history + pull.

Orchestrates the cryptographic primitives (X3DH + Double Ratchet) and the
relay client into a usable HTTP surface for the frontend.
"""

from __future__ import annotations

import base64
import logging
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey
from pydantic import BaseModel, Field
from sqlmodel import Session as DbSession
from sqlmodel import select

from app.crypto import (
    Ratchet,
    WireMessage,
    derive_active,
    derive_passive,
    start_active,
    start_passive,
)
from app.database import get_session
from app.models import (
    Contact,
    Identity,
    Message,
    PreKey,
    Session as SessionRow,
    SignedPreKey,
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
    post_message as relay_post_message,
    pull_pending as relay_pull_pending,
)

router = APIRouter(prefix="/conversations", tags=["conversations"])

log = logging.getLogger(__name__)

ENVELOPE_VERSION = 1


class SendMessageRequest(BaseModel):
    body: str = Field(min_length=1, max_length=8192)


class MessagePublic(BaseModel):
    id: str
    direction: str
    body: str
    status: str
    created_at: datetime
    sent_at: Optional[datetime] = None
    received_at: Optional[datetime] = None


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
    )


def _contact_or_404(db: DbSession, username: str) -> Contact:
    contact = db.exec(
        select(Contact).where(Contact.username == username)
    ).first()
    if contact is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="contact_not_found",
        )
    return contact


def _associated_data(*, initiator_pub: bytes, responder_pub: bytes) -> bytes:
    return initiator_pub + responder_pub


def _to_message_public(msg: Message) -> MessagePublic:
    return MessagePublic(
        id=msg.id,
        direction=msg.direction,
        body=msg.body,
        status=msg.status,
        created_at=msg.created_at,
        sent_at=msg.sent_at,
        received_at=msg.received_at,
    )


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


async def _send_initial_message(
    db: DbSession,
    identity: Identity,
    contact: Contact,
    body: str,
) -> Message:
    try:
        bundle: FetchedBundle = relay_fetch_bundle(contact.username)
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
        plaintext=body.encode("utf-8"),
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

    try:
        relay_post_message(
            to_username=contact.username,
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

    session_row = SessionRow(
        contact_id=contact.id,
        state=start.ratchet.serialize(),
        initiated_by_us=True,
    )
    db.add(session_row)

    now = _utcnow()
    message = Message(
        contact_id=contact.id,
        direction="outgoing",
        body=body,
        status="sent",
        sent_at=now,
    )
    db.add(message)
    db.commit()
    db.refresh(message)
    return message


async def _send_subsequent_message(
    db: DbSession,
    identity: Identity,
    contact: Contact,
    session_row: SessionRow,
    body: str,
) -> Message:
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

    wire = await ratchet.encrypt(body.encode("utf-8"), ad)
    envelope = _build_envelope(wire=wire)

    try:
        relay_post_message(
            to_username=contact.username,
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

    session_row.state = ratchet.serialize()
    session_row.updated_at = _utcnow()
    db.add(session_row)

    now = _utcnow()
    message = Message(
        contact_id=contact.id,
        direction="outgoing",
        body=body,
        status="sent",
        sent_at=now,
    )
    db.add(message)
    db.commit()
    db.refresh(message)
    return message


async def _consume_initial_envelope(
    db: DbSession,
    identity: Identity,
    pending: PendingRelayMessage,
) -> str:
    """Return the textual reason if the message is dropped, empty if decrypted."""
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
            return f"opk_unavailable:{opk_id}"
        opk_priv = opk_row.private_key

    spk = db.exec(
        select(SignedPreKey).where(SignedPreKey.retired_at.is_(None))  # type: ignore[union-attr]
    ).first()
    if spk is None:
        return "signed_prekey_missing"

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
        return f"start_passive_failed:{type(error).__name__}"

    contact = db.exec(
        select(Contact).where(Contact.username == pending.from_username)
    ).first()
    if contact is None:
        contact = Contact(
            username=pending.from_username,
            display_name=pending.from_username,
            identity_public_key=sender_ik_pub,
        )
        db.add(contact)
        db.flush()
    elif contact.identity_public_key != sender_ik_pub:
        return f"identity_mismatch:{pending.from_username}"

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

    db.add(
        Message(
            contact_id=contact.id,
            direction="incoming",
            body=plaintext.decode("utf-8"),
            status="received",
            received_at=pending.received_at,
        )
    )
    return ""


async def _consume_subsequent_envelope(
    db: DbSession,
    identity: Identity,
    pending: PendingRelayMessage,
) -> str:
    contact = db.exec(
        select(Contact).where(Contact.username == pending.from_username)
    ).first()
    if contact is None:
        return f"unknown_sender:{pending.from_username}"

    session_row = db.exec(
        select(SessionRow).where(SessionRow.contact_id == contact.id)
    ).first()
    if session_row is None:
        return f"no_session_for:{pending.from_username}"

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
        return f"decrypt_failed:{type(error).__name__}"

    session_row.state = ratchet.serialize()
    session_row.updated_at = _utcnow()
    db.add(session_row)

    db.add(
        Message(
            contact_id=contact.id,
            direction="incoming",
            body=plaintext.decode("utf-8"),
            status="received",
            received_at=pending.received_at,
        )
    )
    return ""


@router.get("/{username}/messages", response_model=list[MessagePublic])
def list_messages(
    username: str,
    db: DbSession = Depends(get_session),
) -> list[MessagePublic]:
    contact = _contact_or_404(db, username)
    rows = db.exec(
        select(Message)
        .where(Message.contact_id == contact.id)
        .order_by(Message.created_at.asc())
    ).all()
    return [_to_message_public(m) for m in rows]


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
    contact = _contact_or_404(db, username)

    session_row = db.exec(
        select(SessionRow).where(SessionRow.contact_id == contact.id)
    ).first()

    if session_row is None:
        message = await _send_initial_message(db, identity, contact, payload.body)
    else:
        message = await _send_subsequent_message(
            db, identity, contact, session_row, payload.body
        )
    return _to_message_public(message)


@router.post("/pull", response_model=PullSummary)
async def pull_messages(
    db: DbSession = Depends(get_session),
) -> PullSummary:
    identity = _require_identity(db)

    try:
        pending = relay_pull_pending(_credentials(identity))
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

    decrypted = 0
    skipped = 0
    reasons: list[str] = []
    for item in pending:
        envelope = item.envelope
        if envelope.get("x3dh"):
            reason = await _consume_initial_envelope(db, identity, item)
        else:
            reason = await _consume_subsequent_envelope(db, identity, item)
        if reason:
            skipped += 1
            reasons.append(reason)
        else:
            decrypted += 1
    db.commit()

    return PullSummary(decrypted=decrypted, skipped=skipped, reasons=reasons)
