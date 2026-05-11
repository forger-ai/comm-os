"""Encrypted attachment uploads and downloads.

Attachments live as encrypted ciphertext on the relay's blob store and
as plaintext caches under the local Forger workspace. The per-file
AES-GCM key is generated locally and stored alongside the metadata in
the `Attachment` row; it is the only piece that authorizes a peer to
read the file contents. Peers learn the key through the encrypted
message envelope that references the attachment.

This commit lands the upload + download endpoints and the local crypto.
Wiring attachment metadata into outbound message envelopes (so the
recipient learns the key) is the next commit.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlmodel import Session as DbSession
from sqlmodel import select

from app.crypto import (
    BlobAuthenticationFailed,
    decrypt_blob,
    encrypt_blob,
)
from app.database import get_session
from app.models import Attachment, Identity
from app.relay_client import (
    RelayBundleNotFound,
    RelayCredentials,
    RelayError,
    RelayUnauthorized,
    RelayUnavailable,
    download_blob as relay_download_blob,
    upload_blob as relay_upload_blob,
)

router = APIRouter(prefix="/attachments", tags=["attachments"])

log = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024


def _attachments_dir() -> Path:
    """Local directory under the app's data dir for plaintext caches."""
    base = Path(__file__).resolve().parents[3] / "data" / "attachments"
    base.mkdir(parents=True, exist_ok=True)
    return base


class AttachmentPublic(BaseModel):
    id: str
    filename: str
    mime: str
    size: int
    direction: str
    created_at: datetime
    relay_blob_id: str
    has_local: bool


def _to_public(attachment: Attachment) -> AttachmentPublic:
    return AttachmentPublic(
        id=attachment.id,
        filename=attachment.filename,
        mime=attachment.mime,
        size=attachment.size,
        direction=attachment.direction,
        created_at=attachment.created_at,
        relay_blob_id=attachment.relay_blob_id,
        has_local=bool(
            attachment.local_path
            and Path(attachment.local_path).exists()
        ),
    )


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


@router.post(
    "",
    response_model=AttachmentPublic,
    status_code=status.HTTP_201_CREATED,
)
async def upload_attachment(
    file: UploadFile,
    db: DbSession = Depends(get_session),
) -> AttachmentPublic:
    identity = _require_identity(db)
    plaintext = await file.read()
    if not plaintext:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="empty_file",
        )
    if len(plaintext) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="file_too_large",
        )

    encrypted = encrypt_blob(plaintext)

    try:
        upload = relay_upload_blob(encrypted.ciphertext, _credentials(identity))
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

    attachment = Attachment(
        direction="outgoing",
        filename=file.filename or "unnamed",
        mime=file.content_type or "application/octet-stream",
        size=len(plaintext),
        aead_key=encrypted.key,
        relay_blob_id=upload.blob_id,
    )
    db.add(attachment)
    db.flush()

    # Cache the plaintext locally so the user can re-download instantly
    # without round-tripping the relay.
    local_path = _attachments_dir() / attachment.id
    local_path.write_bytes(plaintext)
    attachment.local_path = str(local_path)
    db.add(attachment)
    db.commit()
    db.refresh(attachment)

    return _to_public(attachment)


@router.get("/{attachment_id}", response_model=AttachmentPublic)
def get_attachment_metadata(
    attachment_id: str,
    db: DbSession = Depends(get_session),
) -> AttachmentPublic:
    attachment = db.get(Attachment, attachment_id)
    if attachment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="attachment_not_found",
        )
    return _to_public(attachment)


@router.get("/{attachment_id}/content")
def get_attachment_content(
    attachment_id: str,
    db: DbSession = Depends(get_session),
) -> Response:
    identity = _require_identity(db)
    attachment = db.get(Attachment, attachment_id)
    if attachment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="attachment_not_found",
        )

    plaintext = _load_plaintext(db, identity, attachment)

    return Response(
        content=plaintext,
        media_type=attachment.mime or "application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{attachment.filename}"',
        },
    )


def _load_plaintext(
    db: DbSession,
    identity: Identity,
    attachment: Attachment,
) -> bytes:
    if attachment.local_path:
        path = Path(attachment.local_path)
        if path.exists():
            return path.read_bytes()

    try:
        ciphertext = relay_download_blob(
            attachment.relay_blob_id, _credentials(identity)
        )
    except RelayBundleNotFound as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="blob_not_found_at_relay",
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

    try:
        plaintext = decrypt_blob(attachment.aead_key, ciphertext)
    except BlobAuthenticationFailed as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"attachment_decrypt_failed:{error}",
        ) from error

    local_path = _attachments_dir() / attachment.id
    local_path.write_bytes(plaintext)
    attachment.local_path = str(local_path)
    db.add(attachment)
    db.commit()

    return plaintext
