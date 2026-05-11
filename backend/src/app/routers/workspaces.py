"""Workspaces and channels (Fase 2 — local CRUD only).

This router covers the data-model side of Fase 2: creating workspaces
the local user owns, adding contacts as members, creating channels,
adding members to channels, and listing each. Group messaging itself
(sender keys, encrypted channel messages, fan-out) is the next piece
and lives in a separate commit.

A workspace member is a username (the local user or a known contact).
Channel members must be a subset of workspace members. The local user
who created a workspace is its owner; only the owner can add or remove
members and create or delete channels at this stage.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.crypto import generate_sender_key, serialize_sender_state
from app.database import get_session
from app.models import (
    Channel,
    ChannelMember,
    Contact,
    Identity,
    MyChannelKey,
    Workspace,
    WorkspaceMember,
)

log = logging.getLogger(__name__)

router = APIRouter(tags=["workspaces"])

WORKSPACE_NAME_MIN = 1
WORKSPACE_NAME_MAX = 64
CHANNEL_NAME_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,31}$"
USERNAME_PATTERN = r"^[a-z0-9_]{3,32}$"

ROLE_OWNER = "owner"
ROLE_MEMBER = "member"


# ── Request / response models ────────────────────────────────────────────────


class CreateWorkspaceRequest(BaseModel):
    name: str = Field(min_length=WORKSPACE_NAME_MIN, max_length=WORKSPACE_NAME_MAX)


class AddMemberRequest(BaseModel):
    username: str = Field(pattern=USERNAME_PATTERN)


class CreateChannelRequest(BaseModel):
    name: str = Field(pattern=CHANNEL_NAME_PATTERN)


class WorkspacePublic(BaseModel):
    id: str
    name: str
    owner_username: str
    created_at: datetime
    role: str


class WorkspaceMemberPublic(BaseModel):
    username: str
    role: str
    added_at: datetime


class ChannelPublic(BaseModel):
    id: str
    workspace_id: str
    name: str
    created_by_username: str
    created_at: datetime


class ChannelMemberPublic(BaseModel):
    username: str
    added_at: datetime


# ── Helpers ──────────────────────────────────────────────────────────────────


def _require_identity(db: Session) -> Identity:
    identity = db.exec(select(Identity).limit(1)).first()
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="identity_not_initialized",
        )
    return identity


def _require_workspace(db: Session, workspace_id: str) -> Workspace:
    workspace = db.get(Workspace, workspace_id)
    if workspace is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="workspace_not_found",
        )
    return workspace


def _require_membership(
    db: Session, workspace_id: str, username: str
) -> WorkspaceMember:
    member = db.exec(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.username == username,
        )
    ).first()
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="not_a_workspace_member",
        )
    return member


def _require_owner(
    db: Session, workspace_id: str, username: str
) -> WorkspaceMember:
    member = _require_membership(db, workspace_id, username)
    if member.role != ROLE_OWNER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="not_workspace_owner",
        )
    return member


def _validate_member_username(
    db: Session, identity: Identity, username: str
) -> None:
    """A member username must be either the local identity or a stored contact."""
    if username == identity.username:
        return
    contact = db.exec(
        select(Contact).where(Contact.username == username)
    ).first()
    if contact is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="not_a_contact",
        )


def _require_channel(db: Session, channel_id: str) -> Channel:
    channel = db.get(Channel, channel_id)
    if channel is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="channel_not_found",
        )
    return channel


def _to_workspace_public(
    workspace: Workspace, role: str
) -> WorkspacePublic:
    return WorkspacePublic(
        id=workspace.id,
        name=workspace.name,
        owner_username=workspace.owner_username,
        created_at=workspace.created_at,
        role=role,
    )


def _to_member_public(member: WorkspaceMember) -> WorkspaceMemberPublic:
    return WorkspaceMemberPublic(
        username=member.username,
        role=member.role,
        added_at=member.added_at,
    )


def _to_channel_public(channel: Channel) -> ChannelPublic:
    return ChannelPublic(
        id=channel.id,
        workspace_id=channel.workspace_id,
        name=channel.name,
        created_by_username=channel.created_by_username,
        created_at=channel.created_at,
    )


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _rotate_my_channel_key(db: Session, channel_id: str) -> bool:
    """Replace the local sender state for `channel_id` with a fresh one.

    Mints a new distribution_id, signing key, and chain key, and resets
    `distributed_to_json` to `[]`. Subsequent sends therefore push a
    fresh SKDM to every remaining channel member.

    Returns True if a rotation happened, False if no MyChannelKey exists
    yet for the channel (i.e. the local user has never sent in it).
    """
    mck = db.exec(
        select(MyChannelKey).where(MyChannelKey.channel_id == channel_id)
    ).first()
    if mck is None:
        return False
    fresh = generate_sender_key()
    mck.state_json = json.dumps(serialize_sender_state(fresh)).encode("utf-8")
    mck.distributed_to_json = b"[]"
    mck.updated_at = _utcnow()
    db.add(mck)
    log.info("rotated MyChannelKey for channel %s", channel_id)
    return True


def _rotate_my_channel_keys_in_workspace(
    db: Session, workspace_id: str
) -> None:
    """Rotate the local sender state for every channel of `workspace_id`."""
    channels = db.exec(
        select(Channel).where(Channel.workspace_id == workspace_id)
    ).all()
    for channel in channels:
        _rotate_my_channel_key(db, channel.id)


# ── Workspace endpoints ──────────────────────────────────────────────────────


@router.post(
    "/workspaces",
    response_model=WorkspacePublic,
    status_code=status.HTTP_201_CREATED,
)
def create_workspace(
    payload: CreateWorkspaceRequest,
    db: Session = Depends(get_session),
) -> WorkspacePublic:
    identity = _require_identity(db)
    workspace = Workspace(
        name=payload.name.strip(),
        owner_username=identity.username,
    )
    db.add(workspace)
    db.flush()  # populate workspace.id
    db.add(
        WorkspaceMember(
            workspace_id=workspace.id,
            username=identity.username,
            role=ROLE_OWNER,
        )
    )
    db.commit()
    db.refresh(workspace)
    return _to_workspace_public(workspace, role=ROLE_OWNER)


@router.get("/workspaces", response_model=list[WorkspacePublic])
def list_workspaces(
    db: Session = Depends(get_session),
) -> list[WorkspacePublic]:
    identity = _require_identity(db)
    rows = db.exec(
        select(WorkspaceMember, Workspace)
        .join(Workspace, Workspace.id == WorkspaceMember.workspace_id)
        .where(WorkspaceMember.username == identity.username)
        .order_by(Workspace.created_at.asc())
    ).all()
    return [_to_workspace_public(workspace, member.role) for member, workspace in rows]


@router.get("/workspaces/{workspace_id}", response_model=WorkspacePublic)
def get_workspace(
    workspace_id: str,
    db: Session = Depends(get_session),
) -> WorkspacePublic:
    identity = _require_identity(db)
    workspace = _require_workspace(db, workspace_id)
    member = _require_membership(db, workspace_id, identity.username)
    return _to_workspace_public(workspace, member.role)


@router.delete(
    "/workspaces/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_workspace(
    workspace_id: str,
    db: Session = Depends(get_session),
) -> None:
    identity = _require_identity(db)
    workspace = _require_workspace(db, workspace_id)
    _require_owner(db, workspace_id, identity.username)

    # Cascade clean-up: channel members, channels, workspace members.
    channels = db.exec(
        select(Channel).where(Channel.workspace_id == workspace_id)
    ).all()
    for channel in channels:
        members = db.exec(
            select(ChannelMember).where(ChannelMember.channel_id == channel.id)
        ).all()
        for cm in members:
            db.delete(cm)
    db.flush()
    for channel in channels:
        db.delete(channel)
    db.flush()
    workspace_members = db.exec(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id
        )
    ).all()
    for wm in workspace_members:
        db.delete(wm)
    db.flush()
    db.delete(workspace)
    db.commit()


# ── Workspace member endpoints ───────────────────────────────────────────────


@router.get(
    "/workspaces/{workspace_id}/members",
    response_model=list[WorkspaceMemberPublic],
)
def list_workspace_members(
    workspace_id: str,
    db: Session = Depends(get_session),
) -> list[WorkspaceMemberPublic]:
    identity = _require_identity(db)
    _require_workspace(db, workspace_id)
    _require_membership(db, workspace_id, identity.username)
    rows = db.exec(
        select(WorkspaceMember)
        .where(WorkspaceMember.workspace_id == workspace_id)
        .order_by(WorkspaceMember.added_at.asc())
    ).all()
    return [_to_member_public(m) for m in rows]


@router.post(
    "/workspaces/{workspace_id}/members",
    response_model=WorkspaceMemberPublic,
    status_code=status.HTTP_201_CREATED,
)
def add_workspace_member(
    workspace_id: str,
    payload: AddMemberRequest,
    db: Session = Depends(get_session),
) -> WorkspaceMemberPublic:
    identity = _require_identity(db)
    _require_workspace(db, workspace_id)
    _require_owner(db, workspace_id, identity.username)
    _validate_member_username(db, identity, payload.username)

    existing = db.exec(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.username == payload.username,
        )
    ).first()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="already_a_member",
        )

    member = WorkspaceMember(
        workspace_id=workspace_id,
        username=payload.username,
        role=ROLE_MEMBER,
    )
    db.add(member)
    db.commit()
    db.refresh(member)
    return _to_member_public(member)


@router.delete(
    "/workspaces/{workspace_id}/members/{username}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_workspace_member(
    workspace_id: str,
    username: str,
    db: Session = Depends(get_session),
) -> None:
    identity = _require_identity(db)
    _require_workspace(db, workspace_id)
    _require_owner(db, workspace_id, identity.username)

    if username == identity.username:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="cannot_remove_owner",
        )

    member = db.exec(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.username == username,
        )
    ).first()
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="member_not_found",
        )

    # Also remove from any channels in this workspace.
    channels = db.exec(
        select(Channel).where(Channel.workspace_id == workspace_id)
    ).all()
    channel_ids = [c.id for c in channels]
    if channel_ids:
        affected = db.exec(
            select(ChannelMember).where(
                ChannelMember.channel_id.in_(channel_ids),  # type: ignore[union-attr]
                ChannelMember.username == username,
            )
        ).all()
        for cm in affected:
            db.delete(cm)

    db.delete(member)

    # Forward secrecy: rotate every local sender chain in this workspace
    # so the removed user can no longer derive future message keys with
    # the chain key they previously received.
    _rotate_my_channel_keys_in_workspace(db, workspace_id)

    db.commit()


# ── Channel endpoints ────────────────────────────────────────────────────────


@router.post(
    "/workspaces/{workspace_id}/channels",
    response_model=ChannelPublic,
    status_code=status.HTTP_201_CREATED,
)
def create_channel(
    workspace_id: str,
    payload: CreateChannelRequest,
    db: Session = Depends(get_session),
) -> ChannelPublic:
    identity = _require_identity(db)
    _require_workspace(db, workspace_id)
    _require_owner(db, workspace_id, identity.username)

    existing = db.exec(
        select(Channel).where(
            Channel.workspace_id == workspace_id,
            Channel.name == payload.name,
        )
    ).first()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="channel_name_taken",
        )

    channel = Channel(
        workspace_id=workspace_id,
        name=payload.name,
        created_by_username=identity.username,
    )
    db.add(channel)
    db.flush()
    # Owner is auto-added as a channel member.
    db.add(
        ChannelMember(
            channel_id=channel.id,
            username=identity.username,
        )
    )
    db.commit()
    db.refresh(channel)
    return _to_channel_public(channel)


@router.get(
    "/workspaces/{workspace_id}/channels",
    response_model=list[ChannelPublic],
)
def list_channels(
    workspace_id: str,
    db: Session = Depends(get_session),
) -> list[ChannelPublic]:
    identity = _require_identity(db)
    _require_workspace(db, workspace_id)
    _require_membership(db, workspace_id, identity.username)
    rows = db.exec(
        select(Channel)
        .where(Channel.workspace_id == workspace_id)
        .order_by(Channel.created_at.asc())
    ).all()
    return [_to_channel_public(c) for c in rows]


@router.get("/channels/{channel_id}", response_model=ChannelPublic)
def get_channel(
    channel_id: str,
    db: Session = Depends(get_session),
) -> ChannelPublic:
    identity = _require_identity(db)
    channel = _require_channel(db, channel_id)
    _require_membership(db, channel.workspace_id, identity.username)
    return _to_channel_public(channel)


@router.delete(
    "/channels/{channel_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_channel(
    channel_id: str,
    db: Session = Depends(get_session),
) -> None:
    identity = _require_identity(db)
    channel = _require_channel(db, channel_id)
    _require_owner(db, channel.workspace_id, identity.username)

    members = db.exec(
        select(ChannelMember).where(ChannelMember.channel_id == channel_id)
    ).all()
    for cm in members:
        db.delete(cm)
    db.flush()
    db.delete(channel)
    db.commit()


# ── Channel member endpoints ─────────────────────────────────────────────────


@router.get(
    "/channels/{channel_id}/members",
    response_model=list[ChannelMemberPublic],
)
def list_channel_members(
    channel_id: str,
    db: Session = Depends(get_session),
) -> list[ChannelMemberPublic]:
    identity = _require_identity(db)
    channel = _require_channel(db, channel_id)
    _require_membership(db, channel.workspace_id, identity.username)
    rows = db.exec(
        select(ChannelMember)
        .where(ChannelMember.channel_id == channel_id)
        .order_by(ChannelMember.added_at.asc())
    ).all()
    return [
        ChannelMemberPublic(username=r.username, added_at=r.added_at)
        for r in rows
    ]


@router.post(
    "/channels/{channel_id}/members",
    response_model=ChannelMemberPublic,
    status_code=status.HTTP_201_CREATED,
)
def add_channel_member(
    channel_id: str,
    payload: AddMemberRequest,
    db: Session = Depends(get_session),
) -> ChannelMemberPublic:
    identity = _require_identity(db)
    channel = _require_channel(db, channel_id)
    _require_owner(db, channel.workspace_id, identity.username)

    workspace_member = db.exec(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == channel.workspace_id,
            WorkspaceMember.username == payload.username,
        )
    ).first()
    if workspace_member is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="not_a_workspace_member",
        )

    existing = db.exec(
        select(ChannelMember).where(
            ChannelMember.channel_id == channel_id,
            ChannelMember.username == payload.username,
        )
    ).first()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="already_a_channel_member",
        )

    member = ChannelMember(channel_id=channel_id, username=payload.username)
    db.add(member)
    db.commit()
    db.refresh(member)
    return ChannelMemberPublic(username=member.username, added_at=member.added_at)


@router.delete(
    "/channels/{channel_id}/members/{username}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_channel_member(
    channel_id: str,
    username: str,
    db: Session = Depends(get_session),
) -> None:
    identity = _require_identity(db)
    channel = _require_channel(db, channel_id)
    _require_owner(db, channel.workspace_id, identity.username)

    if username == identity.username:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="cannot_remove_owner_from_channel",
        )

    member = db.exec(
        select(ChannelMember).where(
            ChannelMember.channel_id == channel_id,
            ChannelMember.username == username,
        )
    ).first()
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="channel_member_not_found",
        )
    db.delete(member)

    # Forward secrecy: rotate the local sender chain for this channel
    # so the removed user cannot derive future message keys from the
    # chain key they already had.
    _rotate_my_channel_key(db, channel_id)

    db.commit()
