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

from app.database import get_session
from app.models import Contact, Identity, Session as SessionRow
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


def _public_for_username(rows: list[Contact]) -> ContactPublic:
    """Aggregate device rows for a single peer username into one public view.

    Picks the lowest device_id row as the canonical entry (display_name +
    primary identity public key + added_at) and reports the device count.
    """
    rows_sorted = sorted(rows, key=lambda c: c.device_id)
    primary = rows_sorted[0]
    return ContactPublic(
        username=primary.username,
        display_name=primary.display_name,
        identity_public_key=primary.identity_public_key.hex(),
        added_at=primary.added_at,
        device_count=len(rows_sorted),
    )


@router.get("", response_model=list[ContactPublic])
def list_contacts(session: Session = Depends(get_session)) -> list[ContactPublic]:
    rows = session.exec(select(Contact).order_by(Contact.added_at.asc())).all()
    grouped: dict[str, list[Contact]] = {}
    for row in rows:
        grouped.setdefault(row.username, []).append(row)
    return [_public_for_username(devices) for devices in grouped.values()]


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
    for row in rows:
        session.delete(row)
    session.commit()
