import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.cors import allowed_origins
from app.database_ext import init_app_db
from app.health import router as health_router
from app.relay_ws_client import run_push_consumer
from app.routers.attachments import router as attachments_router
from app.routers.backup import router as backup_router
from app.routers.channel_messages import router as channel_messages_router
from app.routers.contacts import router as contacts_router
from app.routers.conversations import router as conversations_router
from app.routers.identity import router as identity_router
from app.routers.search import router as search_router
from app.routers.workspaces import router as workspaces_router

log = logging.getLogger(__name__)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    init_app_db()

    push_task: asyncio.Task | None = None
    stop_event = asyncio.Event()

    if os.getenv("COMMOS_DISABLE_WS_PUSH", "").lower() not in ("1", "true", "yes"):
        push_task = asyncio.create_task(
            run_push_consumer(stop_event),
            name="commos-push-consumer",
        )

    try:
        yield
    finally:
        stop_event.set()
        if push_task is not None:
            push_task.cancel()
            try:
                await push_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                # Shutdown is best-effort; we never want a hanging task
                # to block the FastAPI lifespan exit.
                log.debug("push consumer task ended on shutdown")


app = FastAPI(
    title="CommOs API",
    version="0.5.0",
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    openapi_url="/api/openapi.json",
    lifespan=_lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health_router, prefix="/api")
app.include_router(identity_router, prefix="/api")
app.include_router(contacts_router, prefix="/api")
app.include_router(conversations_router, prefix="/api")
app.include_router(workspaces_router, prefix="/api")
app.include_router(channel_messages_router, prefix="/api")
app.include_router(search_router, prefix="/api")
app.include_router(attachments_router, prefix="/api")
app.include_router(backup_router, prefix="/api")
