"""Local identity bootstrap and lookup."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.crypto import generate_identity
from app.database import get_session
from app.models import Identity

router = APIRouter(prefix="/identity", tags=["identity"])

USERNAME_PATTERN = r"^[a-z0-9_]{3,32}$"


class InitIdentityRequest(BaseModel):
    username: str = Field(pattern=USERNAME_PATTERN)
    display_name: str = Field(min_length=1, max_length=64)


class IdentityState(BaseModel):
    initialized: bool
    username: Optional[str] = None
    display_name: Optional[str] = None
    identity_public_key: Optional[str] = None
    signing_public_key: Optional[str] = None
    registration_id: Optional[int] = None
    created_at: Optional[datetime] = None


def _current_identity(session: Session) -> Optional[Identity]:
    return session.exec(select(Identity).limit(1)).first()


def _identity_to_state(identity: Identity) -> IdentityState:
    return IdentityState(
        initialized=True,
        username=identity.username,
        display_name=identity.display_name,
        identity_public_key=identity.identity_public_key.hex(),
        signing_public_key=identity.signing_public_key.hex(),
        registration_id=identity.registration_id,
        created_at=identity.created_at,
    )


@router.get("/me", response_model=IdentityState)
def get_me(session: Session = Depends(get_session)) -> IdentityState:
    identity = _current_identity(session)
    if identity is None:
        return IdentityState(initialized=False)
    return _identity_to_state(identity)


@router.post(
    "/init",
    response_model=IdentityState,
    status_code=status.HTTP_201_CREATED,
)
def init_identity(
    payload: InitIdentityRequest,
    session: Session = Depends(get_session),
) -> IdentityState:
    if _current_identity(session) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="identity_already_initialized",
        )

    if session.exec(
        select(Identity).where(Identity.username == payload.username)
    ).first() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="username_taken_locally",
        )

    keys = generate_identity()
    identity = Identity(
        username=payload.username,
        display_name=payload.display_name,
        registration_id=keys.registration_id,
        identity_private_key=keys.identity_private_key,
        identity_public_key=keys.identity_public_key,
        signing_private_key=keys.signing_private_key,
        signing_public_key=keys.signing_public_key,
    )
    session.add(identity)
    session.commit()
    session.refresh(identity)

    return _identity_to_state(identity)
