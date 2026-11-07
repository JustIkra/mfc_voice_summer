from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import cast

from auth.domain import Role, Session, User


class SqliteUserRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def by_id(self, user_id: str) -> User | None:
        return self._row(
            self.connection.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        )

    def by_username(self, username: str) -> User | None:
        return self._row(
            self.connection.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        )

    def list(self) -> list[User]:
        return [
            user
            for row in self.connection.execute("SELECT * FROM users ORDER BY role,username")
            if (user := self._row(row)) is not None
        ]

    def save(self, user: User) -> None:
        self.connection.execute(
            """INSERT INTO users(id,username,role,is_blocked,must_change_password,
            password_changed_at,created_at,password_hash,first_name,last_name)
            VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET username=excluded.username,role=excluded.role,
            is_blocked=excluded.is_blocked,must_change_password=excluded.must_change_password,
            password_changed_at=excluded.password_changed_at,password_hash=excluded.password_hash,
            first_name=excluded.first_name,last_name=excluded.last_name""",
            (
                user.id,
                user.username,
                user.role,
                user.is_blocked,
                user.must_change_password,
                user.password_changed_at.isoformat() if user.password_changed_at else None,
                user.created_at.isoformat(),
                user.password_hash,
                user.first_name,
                user.last_name,
            ),
        )

    def delete(self, user_id: str) -> None:
        self.connection.execute("DELETE FROM users WHERE id=?", (user_id,))

    @staticmethod
    def _row(row: sqlite3.Row | None) -> User | None:
        if row is None:
            return None
        return User(
            str(row["id"]),
            str(row["username"]),
            cast(Role, row["role"]),
            bool(row["is_blocked"]),
            bool(row["must_change_password"]),
            datetime.fromisoformat(row["password_changed_at"])
            if row["password_changed_at"]
            else None,
            datetime.fromisoformat(row["created_at"]),
            str(row["password_hash"]),
            row["first_name"],
            row["last_name"],
        )


class SqliteSessionRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def get(self, token_hash: str) -> Session | None:
        row = self.connection.execute(
            "SELECT * FROM sessions WHERE token_hash=?", (token_hash,)
        ).fetchone()
        if row is None:
            return None
        return Session(
            str(row["token_hash"]),
            str(row["user_id"]),
            datetime.fromisoformat(row["created_at"]),
            datetime.fromisoformat(row["expires_at"]),
            datetime.fromisoformat(row["revoked_at"]) if row["revoked_at"] else None,
        )

    def save(self, session: Session) -> None:
        self.connection.execute(
            "INSERT INTO sessions VALUES(?,?,?,?,NULL)",
            (
                session.token_hash,
                session.user_id,
                session.created_at.isoformat(),
                session.expires_at.isoformat(),
            ),
        )

    def revoke(self, token_hash: str, now: datetime) -> None:
        self.connection.execute(
            "UPDATE sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
            (now.isoformat(), token_hash),
        )

    def revoke_user(self, user_id: str, now: datetime) -> None:
        self.connection.execute(
            "UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
            (now.isoformat(), user_id),
        )


class SqliteLoginAttemptsRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def count(self, key: str, since: datetime) -> int:
        row = self.connection.execute(
            "SELECT attempts,last_failed_at FROM login_attempts WHERE key=?", (key,)
        ).fetchone()
        return (
            int(row["attempts"])
            if row and datetime.fromisoformat(row["last_failed_at"]) >= since
            else 0
        )

    def fail(self, key: str, now: datetime) -> None:
        self.connection.execute(
            """INSERT INTO login_attempts VALUES(?,1,?)
            ON CONFLICT(key) DO UPDATE SET attempts=login_attempts.attempts+1,
            last_failed_at=excluded.last_failed_at""",
            (key, now.isoformat()),
        )

    def clear(self, key: str) -> None:
        self.connection.execute("DELETE FROM login_attempts WHERE key=?", (key,))
