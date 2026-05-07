"""App-specific database initialization for CommOs.

Registers SQLModel tables declared by the app and runs migrations local to
this app on top of the shared `app.database` helper provided by commons.
"""

from __future__ import annotations

from app import models as _models  # noqa: F401  (registers SQLModel tables)
from app.database import init_db


def init_app_db() -> None:
    init_db()
