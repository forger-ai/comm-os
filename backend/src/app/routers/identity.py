"""Local identity bootstrap and lookup."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.crypto import (
    derive_identity_from_seed,
    generate_identity,
    generate_one_time_prekeys,
    generate_signed_prekey,
    phrase_from_seed,
    seed_from_phrase,
)
from app.database import get_session
from app.models import Identity, PreKey, SignedPreKey
from app.relay_client import (
    RelayBundleNotFound,
    RelayCredentials,
    RelayError,
    RelayUnauthorized,
    RelayUnavailable,
    fetch_bundle_stats as relay_fetch_bundle_stats,
    publish_bundle as relay_publish_bundle,
)
from sqlalchemy import func

router = APIRouter(prefix="/identity", tags=["identity"])

USERNAME_PATTERN = r"^[a-z0-9_]{3,32}$"
INITIAL_ONE_TIME_PREKEYS = 100
DEFAULT_REFILL_THRESHOLD = 20
DEFAULT_REFILL_TARGET = 100


class InitIdentityRequest(BaseModel):
    username: str = Field(pattern=USERNAME_PATTERN)
    display_name: str = Field(min_length=1, max_length=64)


class IdentityState(BaseModel):
    initialized: bool
    username: Optional[str] = None
    display_name: Optional[str] = None
    device_id: Optional[int] = None
    identity_public_key: Optional[str] = None
    signing_public_key: Optional[str] = None
    registration_id: Optional[int] = None
    created_at: Optional[datetime] = None


class SignedPreKeyPublic(BaseModel):
    key_id: int
    public_key: str
    signature: str


class PreKeyPublic(BaseModel):
    key_id: int
    public_key: str


class IdentityBundle(BaseModel):
    username: str
    device_id: int = 1
    display_name: str
    registration_id: int
    identity_public_key: str
    signing_public_key: str
    signed_prekey: SignedPreKeyPublic
    one_time_prekeys: list[PreKeyPublic]


def _current_identity(session: Session) -> Optional[Identity]:
    return session.exec(select(Identity).limit(1)).first()


def _identity_to_state(identity: Identity) -> IdentityState:
    return IdentityState(
        initialized=True,
        username=identity.username,
        display_name=identity.display_name,
        device_id=identity.device_id,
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
    _persist_new_identity(
        session=session,
        username=payload.username,
        display_name=payload.display_name,
        keys=keys,
    )
    identity = _current_identity(session)
    assert identity is not None  # just persisted
    return _identity_to_state(identity)


def _persist_new_identity(
    *,
    session: Session,
    username: str,
    display_name: str,
    keys,  # GeneratedIdentity
    device_id: int = 1,
) -> None:
    identity = Identity(
        username=username,
        device_id=device_id,
        display_name=display_name,
        registration_id=keys.registration_id,
        seed=keys.seed,
        identity_private_key=keys.identity_private_key,
        identity_public_key=keys.identity_public_key,
        signing_private_key=keys.signing_private_key,
        signing_public_key=keys.signing_public_key,
    )
    session.add(identity)

    signed = generate_signed_prekey(keys.signing_private_key, key_id=1)
    session.add(
        SignedPreKey(
            key_id=signed.key_id,
            private_key=signed.private_key,
            public_key=signed.public_key,
            signature=signed.signature,
        )
    )

    for prekey in generate_one_time_prekeys(INITIAL_ONE_TIME_PREKEYS):
        session.add(
            PreKey(
                key_id=prekey.key_id,
                private_key=prekey.private_key,
                public_key=prekey.public_key,
            )
        )

    session.commit()


class RecoveryPhraseResponse(BaseModel):
    phrase: str


class RestoreIdentityRequest(BaseModel):
    username: str = Field(pattern=USERNAME_PATTERN)
    display_name: str = Field(min_length=1, max_length=64)
    recovery_phrase: str = Field(min_length=1)


class LinkDeviceRequest(BaseModel):
    """Body for `/identity/link` — registering an additional own device.

    Reuses the same recovery phrase as the user's primary device, picks
    a free `device_id` (>= 2), and publishes a fresh per-device pre-key
    pool to the relay. The signing key is derived from the seed and
    therefore identical across devices, which the relay enforces as the
    cross-device security gate.
    """

    username: str = Field(pattern=USERNAME_PATTERN)
    display_name: str = Field(min_length=1, max_length=64)
    recovery_phrase: str = Field(min_length=1)
    device_id: int = Field(ge=2, le=255)


@router.get("/recovery-phrase", response_model=RecoveryPhraseResponse)
def get_recovery_phrase(
    session: Session = Depends(get_session),
) -> RecoveryPhraseResponse:
    identity = _current_identity(session)
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="identity_not_initialized",
        )
    if not identity.seed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="no_recovery_phrase_for_legacy_identity",
        )
    return RecoveryPhraseResponse(phrase=phrase_from_seed(identity.seed))


class RefillPreKeysRequest(BaseModel):
    threshold: int = Field(default=DEFAULT_REFILL_THRESHOLD, ge=1, le=10_000)
    target: int = Field(default=DEFAULT_REFILL_TARGET, ge=1, le=10_000)


class RefillPreKeysResult(BaseModel):
    generated: int
    skipped_reason: Optional[str]
    remote_remaining_before: Optional[int]
    local_unconsumed_after: int


@router.post("/refill-prekeys", response_model=RefillPreKeysResult)
def refill_prekeys(
    payload: RefillPreKeysRequest = RefillPreKeysRequest(),
    session: Session = Depends(get_session),
) -> RefillPreKeysResult:
    if payload.threshold > payload.target:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="threshold_above_target",
        )

    identity = _current_identity(session)
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="identity_not_initialized",
        )

    try:
        stats = relay_fetch_bundle_stats(identity.username)
    except RelayBundleNotFound:
        return RefillPreKeysResult(
            generated=0,
            skipped_reason="not_published_yet",
            remote_remaining_before=None,
            local_unconsumed_after=_count_local_unconsumed_prekeys(session),
        )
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

    if stats.remaining_one_time_prekeys >= payload.threshold:
        return RefillPreKeysResult(
            generated=0,
            skipped_reason="above_threshold",
            remote_remaining_before=stats.remaining_one_time_prekeys,
            local_unconsumed_after=_count_local_unconsumed_prekeys(session),
        )

    needed = payload.target - stats.remaining_one_time_prekeys
    if needed <= 0:
        return RefillPreKeysResult(
            generated=0,
            skipped_reason="no_refill_needed",
            remote_remaining_before=stats.remaining_one_time_prekeys,
            local_unconsumed_after=_count_local_unconsumed_prekeys(session),
        )

    next_key_id = _next_local_prekey_id(session)
    new_prekeys = generate_one_time_prekeys(needed, start_key_id=next_key_id)
    for prekey in new_prekeys:
        session.add(
            PreKey(
                key_id=prekey.key_id,
                private_key=prekey.private_key,
                public_key=prekey.public_key,
            )
        )
    session.commit()

    bundle = _build_public_bundle(session)
    auth = RelayCredentials(
        username=identity.username,
        signing_private_key=identity.signing_private_key,
        device_id=identity.device_id,
    )
    try:
        relay_publish_bundle(bundle.model_dump(), auth)
    except RelayUnavailable as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"relay_unreachable_after_refill:{error}",
        ) from error
    except RelayUnauthorized as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"relay_unauthorized:{error}",
        ) from error
    except RelayError as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"relay_rejected:{error.status_code}",
        ) from error

    return RefillPreKeysResult(
        generated=len(new_prekeys),
        skipped_reason=None,
        remote_remaining_before=stats.remaining_one_time_prekeys,
        local_unconsumed_after=_count_local_unconsumed_prekeys(session),
    )


def _next_local_prekey_id(session: Session) -> int:
    max_id = session.exec(select(func.max(PreKey.key_id))).first()
    return (max_id or 0) + 1


def _count_local_unconsumed_prekeys(session: Session) -> int:
    rows = session.exec(
        select(PreKey).where(PreKey.consumed_at.is_(None))  # type: ignore[union-attr]
    ).all()
    return len(rows)


@router.post(
    "/restore",
    response_model=IdentityState,
    status_code=status.HTTP_201_CREATED,
)
def restore_identity(
    payload: RestoreIdentityRequest,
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

    try:
        seed = seed_from_phrase(payload.recovery_phrase)
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"invalid_recovery_phrase:{error}",
        ) from error

    keys = derive_identity_from_seed(seed)
    _persist_new_identity(
        session=session,
        username=payload.username,
        display_name=payload.display_name,
        keys=keys,
    )
    identity = _current_identity(session)
    assert identity is not None  # just persisted
    return _identity_to_state(identity)


@router.post(
    "/link",
    response_model=IdentityState,
    status_code=status.HTTP_201_CREATED,
)
def link_device(
    payload: LinkDeviceRequest,
    session: Session = Depends(get_session),
) -> IdentityState:
    """Register THIS install as an additional device of an existing user.

    Mirrors `/restore` but persists the local Identity with a
    non-default `device_id` (>= 2). The user is expected to:

      1. Read the recovery phrase on their primary device
         (`GET /identity/recovery-phrase`).
      2. On the second machine, install CommOs and call this endpoint
         with the phrase and a chosen device_id (typically 2).
      3. The backend derives the same long-term identity, mints fresh
         signed-prekey + 100 OPKs (random per device), persists locally
         and publishes the bundle. The relay accepts the registration
         because the signing key matches what's already on file for
         that username.

    Forward secrecy is preserved per session — each device has its own
    Double Ratchet state with each peer.
    """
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

    try:
        seed = seed_from_phrase(payload.recovery_phrase)
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"invalid_recovery_phrase:{error}",
        ) from error

    keys = derive_identity_from_seed(seed)
    _persist_new_identity(
        session=session,
        username=payload.username,
        display_name=payload.display_name,
        keys=keys,
        device_id=payload.device_id,
    )
    identity = _current_identity(session)
    assert identity is not None  # just persisted
    return _identity_to_state(identity)


def _build_public_bundle(session: Session) -> IdentityBundle:
    identity = _current_identity(session)
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="identity_not_initialized",
        )

    signed = session.exec(
        select(SignedPreKey)
        .where(SignedPreKey.retired_at.is_(None))  # type: ignore[union-attr]
        .order_by(SignedPreKey.created_at.desc())
        .limit(1)
    ).first()
    if signed is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="signed_prekey_missing",
        )

    one_time = session.exec(
        select(PreKey)
        .where(PreKey.consumed_at.is_(None))  # type: ignore[union-attr]
        .order_by(PreKey.key_id.asc())
    ).all()

    return IdentityBundle(
        username=identity.username,
        device_id=identity.device_id,
        display_name=identity.display_name,
        registration_id=identity.registration_id,
        identity_public_key=identity.identity_public_key.hex(),
        signing_public_key=identity.signing_public_key.hex(),
        signed_prekey=SignedPreKeyPublic(
            key_id=signed.key_id,
            public_key=signed.public_key.hex(),
            signature=signed.signature.hex(),
        ),
        one_time_prekeys=[
            PreKeyPublic(key_id=pk.key_id, public_key=pk.public_key.hex())
            for pk in one_time
        ],
    )


@router.get("/bundle", response_model=IdentityBundle)
def get_bundle(session: Session = Depends(get_session)) -> IdentityBundle:
    return _build_public_bundle(session)


class PublishResult(BaseModel):
    username: str
    published_at: datetime
    one_time_prekey_count: int


@router.post("/publish", response_model=PublishResult)
def publish_to_relay(
    session: Session = Depends(get_session),
) -> PublishResult:
    identity = _current_identity(session)
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="identity_not_initialized",
        )
    bundle = _build_public_bundle(session)
    payload = bundle.model_dump()
    auth = RelayCredentials(
        username=identity.username,
        signing_private_key=identity.signing_private_key,
        device_id=identity.device_id,
    )
    try:
        relay_publish_bundle(payload, auth)
    except RelayUnavailable as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"relay_unreachable:{error}",
        ) from error
    except RelayUnauthorized as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"relay_unauthorized:{error}",
        ) from error
    except RelayError as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"relay_rejected:{error.status_code}:{error.detail}",
        ) from error
    except RelayBundleNotFound:  # pragma: no cover - publish never raises this
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="relay_unexpected",
        )

    return PublishResult(
        username=bundle.username,
        published_at=datetime.now(timezone.utc),
        one_time_prekey_count=len(bundle.one_time_prekeys),
    )
