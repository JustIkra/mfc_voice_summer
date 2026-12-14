from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

PASSWORD_MAX_AGE_DAYS = 60
REMEMBERED_SESSION_LIFETIME = timedelta(days=30)
Role = Literal["admin", "user"]


class AuthError(Exception):
    def __init__(self, status_code: int, detail: str, code: str | None = None) -> None:
        super().__init__(detail)
        self.status_code, self.detail, self.code = status_code, detail, code


@dataclass(frozen=True)
class User:
    id: str
    username: str
    role: Role
    is_blocked: bool
    must_change_password: bool
    password_changed_at: datetime | None
    created_at: datetime
    password_hash: str = field(repr=False)

    first_name: str | None = None
    last_name: str | None = None

    def expired(self, now: datetime) -> bool:
        return self.password_changed_at is not None and (
            now - self.password_changed_at >= timedelta(days=PASSWORD_MAX_AGE_DAYS)
        )

    def change_reason(self, now: datetime) -> str | None:
        if self.must_change_password:
            return "first_login"
        if self.expired(now):
            return "expired"
        return None

    def public(self, now: datetime) -> dict[str, object]:
        status = (
            "blocked"
            if self.is_blocked
            else ("password_change_required" if self.change_reason(now) else "active")
        )
        expires = (
            self.password_changed_at + timedelta(days=PASSWORD_MAX_AGE_DAYS)
            if self.password_changed_at
            else None
        )
        return {
            "id": self.id,
            "first_name": self.first_name,
            "last_name": self.last_name,
            "username": self.username,
            "role": self.role,
            "status": status,
            "is_blocked": self.is_blocked,
            "must_change_password": self.change_reason(now) is not None,
            "password_change_required": self.change_reason(now) is not None,
            "password_expired": self.expired(now),
            "password_warning": self.expired(now),
            "password_age_days": max(0, (now - self.password_changed_at).days)
            if self.password_changed_at
            else None,
            "password_expires_at": expires.isoformat() if expires else None,
            "password_changed_at": self.password_changed_at.isoformat()
            if self.password_changed_at
            else None,
            "created_at": self.created_at.isoformat(),
        }


@dataclass(frozen=True)
class Session:
    token_hash: str
    user_id: str
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None

    @property
    def remember_me(self) -> bool:
        return self.expires_at - self.created_at == REMEMBERED_SESSION_LIFETIME


@dataclass(frozen=True)
class AuthSession:
    token: str = field(repr=False)
    payload: dict[str, object] = field(repr=False)
    cookie_max_age: int | None = None


@dataclass(frozen=True)
class Credentials:
    user: dict[str, object]
    temporary_password: str = field(repr=False)


def normalize_name(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value.strip()) > 128:
        raise AuthError(422, "Имя и фамилия должны содержать до 128 символов", "invalid_request")
    return value.strip() or None
