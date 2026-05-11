"""Local backup / restore — encrypted with the user's recovery phrase.

Exports the user's plaintext history (contacts, verifications,
workspaces + channels, messages, channel messages, reactions,
attachments) into a single `.commos-backup` file. The container is
encrypted by `app.crypto.backup` with a key derived from the local
BIP39 seed, so the file can only be opened by someone holding the
recovery phrase.

Imports are idempotent at the row level: every conflict-prone table
has a stable cross-device handle (`client_id` for messages, `id` for
contacts/workspaces/channels/attachments, `(target_kind,
client_message_id, reactor_username, emoji)` for reactions). Re-running
the same import is a no-op rather than a duplicate insert.

What is *not* in the backup: Double Ratchet session state, pre-keys,
peer / my channel keys. Those are device-bound and stale on another
machine; the import recovers content, not crypto state. The recipient
device's future sessions and sender keys are established by the
existing linking + pull flow.
"""

from __future__ import annotations

import json
import logging
import zipfile
from datetime import datetime, timezone


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)
from io import BytesIO
from pathlib import Path
from typing import Any, Iterable, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import Response
from pydantic import BaseModel
from sqlmodel import Session, select

from app.crypto import (
    BackupCorrupt,
    decrypt_backup,
    encrypt_backup,
    seed_from_phrase,
)
from app.database import get_session
from app.models import (
    Attachment,
    Channel,
    ChannelMember,
    ChannelMessage,
    Contact,
    ContactVerification,
    Identity,
    Message,
    Reaction,
    Workspace,
    WorkspaceMember,
)

router = APIRouter(prefix="/backup", tags=["backup"])

log = logging.getLogger(__name__)

BACKUP_FORMAT_VERSION = 1


# ── Export ─────────────────────────────────────────────────────────────────


def _attachments_dir() -> Path:
    base = Path(__file__).resolve().parents[3] / "data" / "attachments"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _serialize_datetime(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return value.isoformat()


def _parse_datetime(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _collect_payload(db: Session, identity: Identity) -> tuple[bytes, list[str]]:
    """Build the in-memory ZIP archive that will be encrypted.

    Returns the archive bytes plus the list of attachment ids that
    were inlined (used in the manifest for diagnostics).
    """
    manifest = {
        "format_version": BACKUP_FORMAT_VERSION,
        "exported_at": _utc_now().isoformat(),
        "identity": {
            "username": identity.username,
            "device_id": identity.device_id,
            "display_name": identity.display_name,
        },
    }

    contacts_payload: list[dict[str, Any]] = []
    for row in db.exec(select(Contact)).all():
        contacts_payload.append(
            {
                "id": row.id,
                "username": row.username,
                "device_id": row.device_id,
                "display_name": row.display_name,
                "identity_public_key": row.identity_public_key.hex(),
                "added_at": _serialize_datetime(row.added_at),
            }
        )

    verifications_payload: list[dict[str, Any]] = []
    for row in db.exec(select(ContactVerification)).all():
        verifications_payload.append(
            {
                "username": row.username,
                "fingerprint_hash": row.fingerprint_hash,
                "verified_at": _serialize_datetime(row.verified_at),
            }
        )

    workspaces_payload: list[dict[str, Any]] = [
        {
            "id": w.id,
            "name": w.name,
            "owner_username": w.owner_username,
            "created_at": _serialize_datetime(w.created_at),
        }
        for w in db.exec(select(Workspace)).all()
    ]
    workspace_members_payload: list[dict[str, Any]] = [
        {
            "workspace_id": m.workspace_id,
            "username": m.username,
            "role": m.role,
            "added_at": _serialize_datetime(m.added_at),
        }
        for m in db.exec(select(WorkspaceMember)).all()
    ]
    channels_payload: list[dict[str, Any]] = [
        {
            "id": c.id,
            "workspace_id": c.workspace_id,
            "name": c.name,
            "created_at": _serialize_datetime(c.created_at),
        }
        for c in db.exec(select(Channel)).all()
    ]
    channel_members_payload: list[dict[str, Any]] = [
        {
            "channel_id": m.channel_id,
            "username": m.username,
            "added_at": _serialize_datetime(m.added_at),
        }
        for m in db.exec(select(ChannelMember)).all()
    ]

    messages_payload: list[dict[str, Any]] = []
    for row in db.exec(select(Message)).all():
        messages_payload.append(
            {
                "id": row.id,
                "contact_id": row.contact_id,
                "client_id": row.client_id,
                "direction": row.direction,
                "body": row.body,
                "status": row.status,
                "sent_at": _serialize_datetime(row.sent_at),
                "received_at": _serialize_datetime(row.received_at),
                "edited_at": _serialize_datetime(row.edited_at),
                "deleted_at": _serialize_datetime(row.deleted_at),
                "reply_to_client_id": row.reply_to_client_id,
                "reply_to_preview": row.reply_to_preview,
                "reply_to_sender_username": row.reply_to_sender_username,
                "created_at": _serialize_datetime(row.created_at),
            }
        )

    channel_messages_payload: list[dict[str, Any]] = []
    for row in db.exec(select(ChannelMessage)).all():
        channel_messages_payload.append(
            {
                "id": row.id,
                "channel_id": row.channel_id,
                "client_id": row.client_id,
                "sender_username": row.sender_username,
                "direction": row.direction,
                "body": row.body,
                "distribution_id_hex": row.distribution_id.hex(),
                "iteration": row.iteration,
                "sent_at": _serialize_datetime(row.sent_at),
                "received_at": _serialize_datetime(row.received_at),
                "edited_at": _serialize_datetime(row.edited_at),
                "deleted_at": _serialize_datetime(row.deleted_at),
                "reply_to_client_id": row.reply_to_client_id,
                "reply_to_preview": row.reply_to_preview,
                "reply_to_sender_username": row.reply_to_sender_username,
                "created_at": _serialize_datetime(row.created_at),
            }
        )

    reactions_payload: list[dict[str, Any]] = [
        {
            "target_kind": r.target_kind,
            "client_message_id": r.client_message_id,
            "reactor_username": r.reactor_username,
            "emoji": r.emoji,
            "created_at": _serialize_datetime(r.created_at),
        }
        for r in db.exec(select(Reaction)).all()
    ]

    attachments_payload: list[dict[str, Any]] = []
    inlined_attachment_ids: list[str] = []
    for att in db.exec(select(Attachment)).all():
        local_path = (
            Path(att.local_path)
            if att.local_path
            else _attachments_dir() / att.id
        )
        has_local = local_path.exists()
        attachments_payload.append(
            {
                "id": att.id,
                "message_id": att.message_id,
                "channel_message_id": att.channel_message_id,
                "direction": att.direction,
                "filename": att.filename,
                "mime": att.mime,
                "size": att.size,
                "aead_key_hex": att.aead_key.hex(),
                "relay_blob_id": att.relay_blob_id,
                "has_inline_plaintext": has_local,
                "created_at": _serialize_datetime(att.created_at),
            }
        )
        if has_local:
            inlined_attachment_ids.append(att.id)

    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("contacts.json", json.dumps(contacts_payload))
        zf.writestr("verifications.json", json.dumps(verifications_payload))
        zf.writestr("workspaces.json", json.dumps(workspaces_payload))
        zf.writestr(
            "workspace_members.json", json.dumps(workspace_members_payload)
        )
        zf.writestr("channels.json", json.dumps(channels_payload))
        zf.writestr(
            "channel_members.json", json.dumps(channel_members_payload)
        )
        zf.writestr("messages.json", json.dumps(messages_payload))
        zf.writestr(
            "channel_messages.json", json.dumps(channel_messages_payload)
        )
        zf.writestr("reactions.json", json.dumps(reactions_payload))
        zf.writestr("attachments.json", json.dumps(attachments_payload))
        for attachment_id in inlined_attachment_ids:
            local_path = _attachments_dir() / attachment_id
            zf.write(local_path, arcname=f"attachments/{attachment_id}")

    return buf.getvalue(), inlined_attachment_ids


def build_encrypted_archive(db: Session, identity: Identity) -> bytes:
    """Produce the seed-encrypted backup container for `identity`.

    Shared between the manual export endpoint and the history-sync
    flow (`POST /api/backup/sync-to-siblings`).
    """
    if not identity.seed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="identity_predates_recovery_phrase",
        )
    archive, _ = _collect_payload(db, identity)
    return encrypt_backup(archive, identity.seed)


def apply_encrypted_archive(
    db: Session, encrypted: bytes, seed: bytes
) -> ImportSummary:
    """Decrypt + merge an encrypted archive into the local DB.

    Mirrors `POST /api/backup/import` but takes the seed and blob
    bytes directly. Used by the history-sync receive path.
    """
    try:
        archive = decrypt_backup(encrypted, seed)
    except BackupCorrupt as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"backup_invalid:{error}",
        ) from error
    return _import_payload(db, archive)


@router.post("/export")
def export_backup(db: Session = Depends(get_session)) -> Response:
    """Return the encrypted backup binary for download."""
    identity = db.exec(select(Identity).limit(1)).first()
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="identity_not_initialized",
        )

    encrypted = build_encrypted_archive(db, identity)

    filename = (
        f"comm-os-backup-{identity.username}-"
        f"{_utc_now().strftime('%Y%m%d-%H%M%S')}.commos-backup"
    )
    return Response(
        content=encrypted,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


# ── Import ─────────────────────────────────────────────────────────────────


class ImportSummary(BaseModel):
    contacts_added: int
    verifications_added: int
    workspaces_added: int
    workspace_members_added: int
    channels_added: int
    channel_members_added: int
    messages_added: int
    channel_messages_added: int
    reactions_added: int
    attachments_added: int
    attachments_with_plaintext: int


def _existing_ids(db: Session, table) -> set:
    return {row.id for row in db.exec(select(table)).all()}


def _import_payload(db: Session, archive_bytes: bytes) -> ImportSummary:
    with zipfile.ZipFile(BytesIO(archive_bytes), "r") as zf:
        names = set(zf.namelist())
        if "manifest.json" not in names:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="missing_manifest",
            )
        manifest = json.loads(zf.read("manifest.json"))
        if manifest.get("format_version") != BACKUP_FORMAT_VERSION:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"unsupported_format_version:{manifest.get('format_version')}",
            )

        contacts = _read_json(zf, "contacts.json")
        verifications = _read_json(zf, "verifications.json")
        workspaces = _read_json(zf, "workspaces.json")
        workspace_members = _read_json(zf, "workspace_members.json")
        channels = _read_json(zf, "channels.json")
        channel_members = _read_json(zf, "channel_members.json")
        messages = _read_json(zf, "messages.json")
        channel_messages = _read_json(zf, "channel_messages.json")
        reactions = _read_json(zf, "reactions.json")
        attachments = _read_json(zf, "attachments.json")

        summary = ImportSummary(
            contacts_added=0,
            verifications_added=0,
            workspaces_added=0,
            workspace_members_added=0,
            channels_added=0,
            channel_members_added=0,
            messages_added=0,
            channel_messages_added=0,
            reactions_added=0,
            attachments_added=0,
            attachments_with_plaintext=0,
        )

        # Insert order matters because of FKs:
        # workspaces → workspace_members + channels
        # channels → channel_members + channel_messages
        # contacts → messages → attachments + reactions

        existing_workspace_ids = _existing_ids(db, Workspace)
        for entry in workspaces:
            if entry["id"] in existing_workspace_ids:
                continue
            db.add(
                Workspace(
                    id=entry["id"],
                    name=entry["name"],
                    owner_username=entry["owner_username"],
                    created_at=_parse_datetime(entry.get("created_at"))
                    or _utc_now(),
                )
            )
            summary.workspaces_added += 1
        db.flush()

        existing_wm = {
            (m.workspace_id, m.username)
            for m in db.exec(select(WorkspaceMember)).all()
        }
        for entry in workspace_members:
            key = (entry["workspace_id"], entry["username"])
            if key in existing_wm:
                continue
            db.add(
                WorkspaceMember(
                    workspace_id=entry["workspace_id"],
                    username=entry["username"],
                    role=entry.get("role", "member"),
                    added_at=_parse_datetime(entry.get("added_at"))
                    or _utc_now(),
                )
            )
            summary.workspace_members_added += 1
        db.flush()

        existing_channel_ids = _existing_ids(db, Channel)
        for entry in channels:
            if entry["id"] in existing_channel_ids:
                continue
            db.add(
                Channel(
                    id=entry["id"],
                    workspace_id=entry["workspace_id"],
                    name=entry["name"],
                    created_at=_parse_datetime(entry.get("created_at"))
                    or _utc_now(),
                )
            )
            summary.channels_added += 1
        db.flush()

        existing_cm = {
            (m.channel_id, m.username)
            for m in db.exec(select(ChannelMember)).all()
        }
        for entry in channel_members:
            key = (entry["channel_id"], entry["username"])
            if key in existing_cm:
                continue
            db.add(
                ChannelMember(
                    channel_id=entry["channel_id"],
                    username=entry["username"],
                    added_at=_parse_datetime(entry.get("added_at"))
                    or _utc_now(),
                )
            )
            summary.channel_members_added += 1
        db.flush()

        # Contacts keyed on (username, device_id).
        existing_contacts = {
            (c.username, c.device_id): c.id
            for c in db.exec(select(Contact)).all()
        }
        contact_id_remap: dict[str, str] = {}
        for entry in contacts:
            key = (entry["username"], entry["device_id"])
            if key in existing_contacts:
                contact_id_remap[entry["id"]] = existing_contacts[key]
                continue
            new_row = Contact(
                id=entry["id"],
                username=entry["username"],
                device_id=entry["device_id"],
                display_name=entry.get("display_name"),
                identity_public_key=bytes.fromhex(
                    entry["identity_public_key"]
                ),
                added_at=_parse_datetime(entry.get("added_at"))
                or _utc_now(),
            )
            db.add(new_row)
            contact_id_remap[entry["id"]] = entry["id"]
            summary.contacts_added += 1
        db.flush()

        existing_verifs = {
            v.username for v in db.exec(select(ContactVerification)).all()
        }
        for entry in verifications:
            if entry["username"] in existing_verifs:
                continue
            db.add(
                ContactVerification(
                    username=entry["username"],
                    fingerprint_hash=entry["fingerprint_hash"],
                    verified_at=_parse_datetime(entry.get("verified_at"))
                    or _utc_now(),
                )
            )
            summary.verifications_added += 1
        db.flush()

        # Messages: skip if `client_id` already exists locally; rows
        # without client_id (legacy) are skipped entirely because they
        # can't be deduplicated safely.
        existing_message_client_ids = {
            row.client_id
            for row in db.exec(select(Message)).all()
            if row.client_id
        }
        message_id_remap: dict[str, str] = {}
        for entry in messages:
            cid = entry.get("client_id")
            if not cid:
                continue
            if cid in existing_message_client_ids:
                # Find local id for attachment remap
                local = db.exec(
                    select(Message).where(Message.client_id == cid)
                ).first()
                if local is not None:
                    message_id_remap[entry["id"]] = local.id
                continue
            new_contact_id = contact_id_remap.get(entry["contact_id"])
            if new_contact_id is None:
                # Source has a contact we can't reconstruct.
                continue
            new_row = Message(
                id=entry["id"],
                contact_id=new_contact_id,
                client_id=cid,
                direction=entry["direction"],
                body=entry.get("body") or "",
                status=entry.get("status", "received"),
                sent_at=_parse_datetime(entry.get("sent_at")),
                received_at=_parse_datetime(entry.get("received_at")),
                edited_at=_parse_datetime(entry.get("edited_at")),
                deleted_at=_parse_datetime(entry.get("deleted_at")),
                reply_to_client_id=entry.get("reply_to_client_id"),
                reply_to_preview=entry.get("reply_to_preview"),
                reply_to_sender_username=entry.get("reply_to_sender_username"),
                created_at=_parse_datetime(entry.get("created_at"))
                or _utc_now(),
            )
            db.add(new_row)
            message_id_remap[entry["id"]] = entry["id"]
            summary.messages_added += 1
        db.flush()

        # Channel messages.
        existing_cm_client_ids = {
            row.client_id
            for row in db.exec(select(ChannelMessage)).all()
            if row.client_id
        }
        channel_message_id_remap: dict[str, str] = {}
        for entry in channel_messages:
            cid = entry.get("client_id")
            if not cid:
                continue
            if cid in existing_cm_client_ids:
                local = db.exec(
                    select(ChannelMessage).where(
                        ChannelMessage.client_id == cid
                    )
                ).first()
                if local is not None:
                    channel_message_id_remap[entry["id"]] = local.id
                continue
            db.add(
                ChannelMessage(
                    id=entry["id"],
                    channel_id=entry["channel_id"],
                    client_id=cid,
                    sender_username=entry["sender_username"],
                    direction=entry["direction"],
                    body=entry.get("body") or "",
                    distribution_id=bytes.fromhex(
                        entry["distribution_id_hex"]
                    ),
                    iteration=entry["iteration"],
                    sent_at=_parse_datetime(entry.get("sent_at")),
                    received_at=_parse_datetime(entry.get("received_at")),
                    edited_at=_parse_datetime(entry.get("edited_at")),
                    deleted_at=_parse_datetime(entry.get("deleted_at")),
                    reply_to_client_id=entry.get("reply_to_client_id"),
                    reply_to_preview=entry.get("reply_to_preview"),
                    reply_to_sender_username=entry.get(
                        "reply_to_sender_username"
                    ),
                    created_at=_parse_datetime(entry.get("created_at"))
                    or _utc_now(),
                )
            )
            channel_message_id_remap[entry["id"]] = entry["id"]
            summary.channel_messages_added += 1
        db.flush()

        existing_reactions = {
            (r.target_kind, r.client_message_id, r.reactor_username, r.emoji)
            for r in db.exec(select(Reaction)).all()
        }
        for entry in reactions:
            key = (
                entry["target_kind"],
                entry["client_message_id"],
                entry["reactor_username"],
                entry["emoji"],
            )
            if key in existing_reactions:
                continue
            db.add(
                Reaction(
                    target_kind=entry["target_kind"],
                    client_message_id=entry["client_message_id"],
                    reactor_username=entry["reactor_username"],
                    emoji=entry["emoji"],
                    created_at=_parse_datetime(entry.get("created_at"))
                    or _utc_now(),
                )
            )
            summary.reactions_added += 1
        db.flush()

        existing_attachment_ids = _existing_ids(db, Attachment)
        for entry in attachments:
            if entry["id"] in existing_attachment_ids:
                continue
            # Skip attachments whose owning message/channel-message
            # couldn't be reconstructed locally.
            message_id = entry.get("message_id")
            channel_message_id = entry.get("channel_message_id")
            if message_id is not None:
                local_owner = message_id_remap.get(message_id)
            elif channel_message_id is not None:
                local_owner = channel_message_id_remap.get(channel_message_id)
            else:
                local_owner = None
            local_path: Optional[str] = None
            if entry.get("has_inline_plaintext"):
                payload_name = f"attachments/{entry['id']}"
                if payload_name in names:
                    target_path = _attachments_dir() / entry["id"]
                    target_path.write_bytes(zf.read(payload_name))
                    local_path = str(target_path)
                    summary.attachments_with_plaintext += 1
            row = Attachment(
                id=entry["id"],
                message_id=message_id if message_id_remap.get(message_id) else None,
                channel_message_id=(
                    channel_message_id
                    if channel_message_id_remap.get(channel_message_id)
                    else None
                ),
                direction=entry.get("direction", "incoming"),
                filename=entry["filename"],
                mime=entry["mime"],
                size=entry["size"],
                aead_key=bytes.fromhex(entry["aead_key_hex"]),
                relay_blob_id=entry["relay_blob_id"],
                local_path=local_path,
                created_at=_parse_datetime(entry.get("created_at"))
                or _utc_now(),
            )
            db.add(row)
            summary.attachments_added += 1

        db.commit()
        return summary


def _read_json(zf: zipfile.ZipFile, name: str) -> Iterable[dict[str, Any]]:
    if name not in zf.namelist():
        return []
    return json.loads(zf.read(name))


# ── History sync to own siblings ───────────────────────────────────────────


class SyncToSiblingsResult(BaseModel):
    blob_id: str
    size: int
    siblings_notified: int


@router.post("/sync-to-siblings", response_model=SyncToSiblingsResult)
async def sync_to_siblings(db: Session = Depends(get_session)) -> SyncToSiblingsResult:
    """Build an encrypted backup, upload it to the relay, and offer it
    via 1:1 envelopes to every other device of the local user.

    The receiving devices share the BIP39 seed (Design B multi-device),
    so they can open the container with their own copy of the seed —
    no extra key exchange. Each receiver dedupes on `blob_id` via the
    `HistorySyncImport` table, so a stale re-sync is a no-op.
    """
    identity = db.exec(select(Identity).limit(1)).first()
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="identity_not_initialized",
        )

    encrypted = build_encrypted_archive(db, identity)

    from app.relay_client import (
        RelayCredentials,
        RelayError,
        RelayUnauthorized,
        RelayUnavailable,
        upload_blob as relay_upload_blob,
    )

    auth = RelayCredentials(
        username=identity.username,
        signing_private_key=identity.signing_private_key,
        device_id=identity.device_id,
    )
    try:
        upload = relay_upload_blob(encrypted, auth)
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

    from app.routers.conversations import (
        KIND_HISTORY_SYNC_OFFER,
        _ensure_own_sibling_contacts,
        send_one_to_one_payload,
    )

    siblings = _ensure_own_sibling_contacts(db, identity)
    if not siblings:
        return SyncToSiblingsResult(
            blob_id=upload.blob_id,
            size=upload.size,
            siblings_notified=0,
        )

    offer_bytes = json.dumps(
        {
            "kind": KIND_HISTORY_SYNC_OFFER,
            "blob_id": upload.blob_id,
            "size": upload.size,
        }
    ).encode("utf-8")

    notified = 0
    for sibling in siblings:
        try:
            await send_one_to_one_payload(db, identity, sibling, offer_bytes)
            notified += 1
        except HTTPException as error:
            log.info(
                "history_sync offer to device %s failed: %s",
                sibling.device_id,
                getattr(error, "detail", error),
            )
    return SyncToSiblingsResult(
        blob_id=upload.blob_id,
        size=upload.size,
        siblings_notified=notified,
    )


@router.post("/import", response_model=ImportSummary)
async def import_backup(
    file: UploadFile = File(...),
    recovery_phrase: str = Form(...),
    db: Session = Depends(get_session),
) -> ImportSummary:
    """Decrypt + merge a `.commos-backup` file into the local database."""
    identity = db.exec(select(Identity).limit(1)).first()
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="identity_not_initialized",
        )

    try:
        seed = seed_from_phrase(recovery_phrase)
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"invalid_recovery_phrase:{error}",
        ) from error

    blob = await file.read()
    try:
        archive = decrypt_backup(blob, seed)
    except BackupCorrupt as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"backup_invalid:{error}",
        ) from error

    return _import_payload(db, archive)
