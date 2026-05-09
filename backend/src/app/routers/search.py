"""Local full-text search across decrypted message history.

Searches the SQLite FTS5 `message_search` virtual table that the
`database_ext` migration keeps in sync with `message` (1:1) and
`channelmessage` (group) inserts and deletes. The index is local-only
and never leaves the device — this endpoint is the only consumer.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import text
from sqlmodel import Session

from app.database import get_session
from app.models import (
    Channel,
    ChannelMessage,
    Contact,
    Message,
    Workspace,
)

router = APIRouter(tags=["search"])


SNIPPET_LEFT = "<mark>"
SNIPPET_RIGHT = "</mark>"
SNIPPET_ELLIPSIS = "..."
SNIPPET_TOKENS = 16


class SearchHitPublic(BaseModel):
    kind: str
    message_id: str
    body: str
    snippet: str
    created_at: datetime
    direction: Optional[str] = None
    contact_username: Optional[str] = None
    sender_username: Optional[str] = None
    channel_id: Optional[str] = None
    channel_name: Optional[str] = None
    workspace_id: Optional[str] = None
    workspace_name: Optional[str] = None


@router.get("/search", response_model=list[SearchHitPublic])
def search_messages(
    q: str = Query(..., min_length=1, max_length=512),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_session),
) -> list[SearchHitPublic]:
    raw = q.strip()
    if not raw:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="empty_query",
        )

    fts_query = _to_fts_match(raw)

    try:
        rows = db.execute(
            text(
                "SELECT kind, ref_id, "
                "snippet(message_search, 0, :left, :right, :ellipsis, :tokens) "
                "AS snippet "
                "FROM message_search "
                "WHERE message_search MATCH :q "
                "ORDER BY rank "
                "LIMIT :limit"
            ),
            {
                "q": fts_query,
                "limit": limit,
                "left": SNIPPET_LEFT,
                "right": SNIPPET_RIGHT,
                "ellipsis": SNIPPET_ELLIPSIS,
                "tokens": SNIPPET_TOKENS,
            },
        ).fetchall()
    except Exception as error:  # pragma: no cover - sqlite-specific syntax errors
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"invalid_query:{type(error).__name__}",
        ) from error

    hits: list[SearchHitPublic] = []
    for row in rows:
        kind = row[0]
        ref_id = row[1]
        snippet = row[2]
        if kind == "1to1":
            hit = _hydrate_one_to_one_hit(db, ref_id, snippet)
        elif kind == "channel":
            hit = _hydrate_channel_hit(db, ref_id, snippet)
        else:
            continue
        if hit is not None:
            hits.append(hit)
    return hits


def _to_fts_match(query: str) -> str:
    """Normalize a user query into FTS5 MATCH syntax.

    Splits on whitespace and turns each token into a quoted prefix so
    casual queries ("presupuesto Q2") behave like a Google search rather
    than failing with FTS5 syntax errors when users type punctuation.
    """
    tokens: list[str] = []
    for raw in query.split():
        token = "".join(ch for ch in raw if ch.isalnum() or ch in "_-")
        if not token:
            continue
        tokens.append(f"\"{token}\"*")
    if not tokens:
        return f"\"{query}\""
    return " ".join(tokens)


def _hydrate_one_to_one_hit(
    db: Session, message_id: Any, snippet: str
) -> Optional[SearchHitPublic]:
    msg = db.get(Message, message_id)
    if msg is None:
        return None
    contact = db.get(Contact, msg.contact_id)
    return SearchHitPublic(
        kind="1to1",
        message_id=msg.id,
        body=msg.body,
        snippet=snippet,
        created_at=msg.created_at,
        direction=msg.direction,
        contact_username=contact.username if contact else None,
    )


def _hydrate_channel_hit(
    db: Session, message_id: Any, snippet: str
) -> Optional[SearchHitPublic]:
    msg = db.get(ChannelMessage, message_id)
    if msg is None:
        return None
    channel = db.get(Channel, msg.channel_id)
    workspace = db.get(Workspace, channel.workspace_id) if channel else None
    return SearchHitPublic(
        kind="channel",
        message_id=msg.id,
        body=msg.body,
        snippet=snippet,
        created_at=msg.created_at,
        sender_username=msg.sender_username,
        channel_id=channel.id if channel else None,
        channel_name=channel.name if channel else None,
        workspace_id=workspace.id if workspace else None,
        workspace_name=workspace.name if workspace else None,
    )
