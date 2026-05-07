"""Contact management.

Adding a contact fetches their published bundle from the relay, verifies
the signed pre-key signature against the contact's signing key, and
persists the public material locally. Establishing a Double Ratchet
session happens later, when the first message is sent or received.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.database import get_session
from app.models import Contact, Identity
from app.relay_client import (
    FetchedBundle,
    RelayBundleNotFound,
    RelayError,
    RelayUnavailable,
    fetch_bundle as relay_fetch_bundle,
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


def _contact_to_public(contact: Contact) -> ContactPublic:
    return ContactPublic(
        username=contact.username,
        display_name=contact.display_name,
        identity_public_key=contact.identity_public_key.hex(),
        added_at=contact.added_at,
    )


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


@router.get("", response_model=list[ContactPublic])
def list_contacts(session: Session = Depends(get_session)) -> list[ContactPublic]:
    rows = session.exec(select(Contact).order_by(Contact.added_at.asc())).all()
    return [_contact_to_public(c) for c in rows]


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

    try:
        bundle = relay_fetch_bundle(payload.username)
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

    _verify_signed_prekey(bundle)

    contact = Contact(
        username=bundle.username,
        display_name=bundle.display_name,
        identity_public_key=bundle.identity_public_key,
    )
    session.add(contact)
    session.commit()
    session.refresh(contact)
    return _contact_to_public(contact)


@router.delete(
    "/{username}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_contact(
    username: str,
    session: Session = Depends(get_session),
) -> None:
    contact = session.exec(
        select(Contact).where(Contact.username == username)
    ).first()
    if contact is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="contact_not_found",
        )
    session.delete(contact)
    session.commit()
