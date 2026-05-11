"""Contact management.

Adding a contact fetches every published device bundle for the username
from the relay, verifies each device's signed pre-key signature against
its signing key, and persists one Contact row per device. Establishing
a Double Ratchet session happens later, when the first message is sent
or received against that specific device.

Single-device peers produce one Contact row with `device_id=1`. The UI
groups by username so a peer with two devices still shows up as one
contact entry.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey
from pydantic import BaseModel, Field
from sqlmodel import Session, delete, select

from app.crypto import compute_safety_number
from app.database import get_session
from app.models import (
    Contact,
    ContactVerification,
    Identity,
    Session as SessionRow,
)
from app.relay_client import (
    FetchedBundle,
    RelayBundleNotFound,
    RelayError,
    RelayUnavailable,
    fetch_bundle as relay_fetch_bundle,
    fetch_bundles as relay_fetch_bundles,
)

router = APIRouter(prefix="/contacts", tags=["contacts"])

USERNAME_PATTERN = r"^[a-z0-9_]{3,32}$"


class AddContactRequest(BaseModel):
    username: str = Field(pattern=USERNAME_PATTERN)


class ContactPublic(BaseModel):
    username: str
    display_name: Optional[str]
    identity_public_key: str
    added_at: datetime
    device_count: int = 1
    verified_at: Optional[datetime] = None


class SafetyNumberPublic(BaseModel):
    username: str
    hex: str
    formatted: str
    verified_at: Optional[datetime] = None


class VerifyContactRequest(BaseModel):
    fingerprint_hex: str = Field(min_length=64, max_length=64)


def _verify_signed_prekey(bundle: FetchedBundle) -> None:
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


def _public_for_username(
    rows: list[Contact], session: Optional[Session] = None
) -> ContactPublic:
    """Aggregate device rows for a single peer username into one public view.

    Picks the lowest device_id row as the canonical entry (display_name +
    primary identity public key + added_at) and reports the device count.
    If `session` is provided, looks up the live verification status and
    invalidates it when the stored fingerprint snapshot no longer
    matches the current key (i.e., the peer rotated identity keys).
    """
    rows_sorted = sorted(rows, key=lambda c: c.device_id)
    primary = rows_sorted[0]
    verified_at = None
    if session is not None:
        verified_at = _live_verification_timestamp(
            session, primary.username, primary.identity_public_key
        )
    return ContactPublic(
        username=primary.username,
        display_name=primary.display_name,
        identity_public_key=primary.identity_public_key.hex(),
        added_at=primary.added_at,
        device_count=len(rows_sorted),
        verified_at=verified_at,
    )


def _live_verification_timestamp(
    session: Session, username: str, identity_public_key: bytes
) -> Optional[datetime]:
    """Return the verification timestamp iff the stored snapshot still matches.

    Pulled into a helper so list_contacts and the verify endpoints
    both apply the same staleness check.
    """
    identity = session.exec(select(Identity).limit(1)).first()
    if identity is None:
        return None
    record = session.exec(
        select(ContactVerification).where(
            ContactVerification.username == username
        )
    ).first()
    if record is None:
        return None
    expected = compute_safety_number(
        identity.identity_public_key, identity_public_key
    )
    if expected.hex != record.fingerprint_hash:
        return None
    return record.verified_at


@router.get("", response_model=list[ContactPublic])
def list_contacts(session: Session = Depends(get_session)) -> list[ContactPublic]:
    rows = session.exec(select(Contact).order_by(Contact.added_at.asc())).all()
    grouped: dict[str, list[Contact]] = {}
    for row in rows:
        grouped.setdefault(row.username, []).append(row)
    return [
        _public_for_username(devices, session)
        for devices in grouped.values()
    ]


@router.post(
    "",
    response_model=ContactPublic,
    status_code=status.HTTP_201_CREATED,
)
def add_contact(
    payload: AddContactRequest,
    session: Session = Depends(get_session),
) -> ContactPublic:
    identity = session.exec(select(Identity).limit(1)).first()
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="identity_not_initialized",
        )
    if payload.username == identity.username:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="cannot_add_self",
        )

    existing = session.exec(
        select(Contact).where(Contact.username == payload.username)
    ).first()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="contact_already_exists",
        )

    bundles = _fetch_peer_bundles(payload.username)
    for bundle in bundles:
        _verify_signed_prekey(bundle)

    persisted: list[Contact] = []
    for bundle in bundles:
        contact = Contact(
            username=bundle.username,
            device_id=bundle.device_id,
            display_name=bundle.display_name,
            identity_public_key=bundle.identity_public_key,
        )
        session.add(contact)
        persisted.append(contact)
    session.commit()
    for contact in persisted:
        session.refresh(contact)
    return _public_for_username(persisted)


def _fetch_peer_bundles(username: str) -> list[FetchedBundle]:
    """Wrap relay errors into HTTP errors and ensure at least one device."""
    try:
        bundles = relay_fetch_bundles(username)
    except RelayBundleNotFound as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="bundle_not_found_at_relay",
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
    if not bundles:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="bundle_not_found_at_relay",
        )
    return bundles


@router.delete(
    "/{username}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_contact(
    username: str,
    session: Session = Depends(get_session),
) -> None:
    rows = session.exec(
        select(Contact).where(Contact.username == username)
    ).all()
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="contact_not_found",
        )
    contact_ids = [r.id for r in rows]
    # Drop all sessions associated with this peer's devices first to
    # respect the FK on `session.contact_id`.
    session.exec(
        delete(SessionRow).where(SessionRow.contact_id.in_(contact_ids))  # type: ignore[union-attr]
    )
    session.exec(
        delete(ContactVerification).where(
            ContactVerification.username == username
        )
    )
    for row in rows:
        session.delete(row)
    session.commit()


# ── Identity verification (out-of-band safety numbers) ─────────────────────


def _own_identity_or_409(session: Session) -> Identity:
    identity = session.exec(select(Identity).limit(1)).first()
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="identity_not_initialized",
        )
    return identity


def _peer_identity_pubkey(session: Session, username: str) -> bytes:
    """All Contact rows for a username share an identity_public_key
    because of the seed-shared multi-device model. Pick any row."""
    row = session.exec(
        select(Contact)
        .where(Contact.username == username)
        .order_by(Contact.device_id.asc())  # type: ignore[union-attr]
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="contact_not_found",
        )
    return row.identity_public_key


@router.get("/{username}/safety-number", response_model=SafetyNumberPublic)
def get_safety_number(
    username: str,
    session: Session = Depends(get_session),
) -> SafetyNumberPublic:
    """Return the current safety-number for the (me, peer) pair.

    Both sides see the same string regardless of who runs the query
    (the function sorts the two identity public keys before hashing).
    The same response also reports whether the contact is currently
    verified (with the staleness check applied).
    """
    identity = _own_identity_or_409(session)
    peer_pub = _peer_identity_pubkey(session, username)
    sn = compute_safety_number(identity.identity_public_key, peer_pub)
    verified_at = _live_verification_timestamp(session, username, peer_pub)
    return SafetyNumberPublic(
        username=username,
        hex=sn.hex,
        formatted=sn.formatted,
        verified_at=verified_at,
    )


@router.post("/{username}/verify", response_model=ContactPublic)
def verify_contact(
    username: str,
    payload: VerifyContactRequest,
    session: Session = Depends(get_session),
) -> ContactPublic:
    """Mark `username` as verified.

    The user pastes (or confirms) the fingerprint they just compared
    out-of-band; the backend re-derives it from the local identity +
    contact rows and rejects the request if it does not match. This
    way a corrupt frontend can't silently flip the bit.
    """
    identity = _own_identity_or_409(session)
    peer_pub = _peer_identity_pubkey(session, username)
    sn = compute_safety_number(identity.identity_public_key, peer_pub)
    if payload.fingerprint_hex.lower() != sn.hex.lower():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="fingerprint_mismatch",
        )

    existing = session.exec(
        select(ContactVerification).where(
            ContactVerification.username == username
        )
    ).first()
    if existing is None:
        session.add(
            ContactVerification(
                username=username,
                fingerprint_hash=sn.hex,
            )
        )
    else:
        existing.fingerprint_hash = sn.hex
        existing.verified_at = datetime.now()
        session.add(existing)
    session.commit()

    rows = session.exec(
        select(Contact).where(Contact.username == username)
    ).all()
    return _public_for_username(list(rows), session)


@router.delete(
    "/{username}/verify",
    status_code=status.HTTP_204_NO_CONTENT,
)
def unverify_contact(
    username: str,
    session: Session = Depends(get_session),
) -> None:
    record = session.exec(
        select(ContactVerification).where(
            ContactVerification.username == username
        )
    ).first()
    if record is None:
        return
    session.delete(record)
    session.commit()
