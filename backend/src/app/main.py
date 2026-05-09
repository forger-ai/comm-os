from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.cors import allowed_origins
from app.database_ext import init_app_db
from app.health import router as health_router
from app.routers.attachments import router as attachments_router
from app.routers.channel_messages import router as channel_messages_router
from app.routers.contacts import router as contacts_router
from app.routers.conversations import router as conversations_router
from app.routers.identity import router as identity_router
from app.routers.search import router as search_router
from app.routers.workspaces import router as workspaces_router

app = FastAPI(
    title="CommOs API",
    version="0.3.1",
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    openapi_url="/api/openapi.json",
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


@app.on_event("startup")
def on_startup() -> None:
    init_app_db()
