from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from auth.database import AuthDatabase
from auth.passwords import PasswordHasher, PasswordPolicy
from auth.service import AuthService


def _boolean(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    if value.lower() in {"yes", "true", "1", "on"}:
        return True
    if value.lower() in {"no", "false", "0", "off"}:
        return False
    raise ValueError(f"{name} must be yes/no")


@dataclass(frozen=True)
class AuthSettings:
    db_path: Path = Path(".data/auth.sqlite3")
    admin_username: str = "admin"
    admin_password_hash: str | None = field(default=None, repr=False)
    admin_initial_password: str | None = field(default=None, repr=False)
    admin_force_change: bool = False
    cookie_secure: bool = True
    session_hours: int = 12
    public_origin: str | None = None

    @classmethod
    def from_env(cls) -> AuthSettings:
        hours = int(os.getenv("VOICE_AUTH_SESSION_HOURS", "12"))
        if not 1 <= hours <= 168:
            raise ValueError("VOICE_AUTH_SESSION_HOURS must be between 1 and 168")
        return cls(
            db_path=Path(os.getenv("VOICE_AUTH_DB_PATH", ".data/auth.sqlite3")),
            admin_username=os.getenv("VOICE_AUTH_ADMIN_USERNAME", "admin"),
            admin_password_hash=os.getenv("VOICE_AUTH_ADMIN_PASSWORD_HASH") or None,
            admin_initial_password=os.getenv("VOICE_AUTH_ADMIN_INITIAL_PASSWORD") or None,
            admin_force_change=_boolean("VOICE_AUTH_ADMIN_FORCE_CHANGE", False),
            cookie_secure=_boolean("VOICE_AUTH_COOKIE_SECURE", True),
            session_hours=hours,
            public_origin=os.getenv("VOICE_AUTH_PUBLIC_ORIGIN") or None,
        )


@dataclass(frozen=True)
class AuthApplication:
    settings: AuthSettings
    database: AuthDatabase
    service: AuthService


def build_auth_application(
    settings: AuthSettings | None = None,
    *,
    clock: Callable[[], datetime] | None = None,
    hasher: PasswordHasher | None = None,
) -> AuthApplication:
    settings = settings or AuthSettings.from_env()
    database = AuthDatabase(settings.db_path)
    database.migrate()
    service = AuthService(
        database.transaction,
        hasher or PasswordHasher(),
        PasswordPolicy(),
        clock or (lambda: datetime.now(ZoneInfo("Europe/Moscow"))),
        settings.session_hours,
    )
    service.bootstrap(
        settings.admin_username,
        settings.admin_initial_password,
        settings.admin_password_hash,
        settings.admin_force_change,
    )
    return AuthApplication(settings, database, service)
