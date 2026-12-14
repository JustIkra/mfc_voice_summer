from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from auth.ports import AuthRepositories
from auth.repositories import (
    SqliteLoginAttemptsRepository,
    SqliteSessionRepository,
    SqliteUserRepository,
)


class AuthDatabase:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(descriptor)
        self.path.chmod(0o600)
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=10000")
        try:
            yield connection
        finally:
            connection.close()

    def migrate(self) -> None:
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            version = c.execute("PRAGMA user_version").fetchone()[0]
            if version > 3:
                raise ValueError("Auth database version is newer than supported version 3")
            if version == 0:
                for statement in (
                    """CREATE TABLE users(
                        id TEXT PRIMARY KEY,username TEXT UNIQUE NOT NULL,
                        role TEXT NOT NULL CHECK(role IN ('admin','user')),
                        is_blocked INTEGER NOT NULL CHECK(is_blocked IN (0,1)),
                        must_change_password INTEGER NOT NULL CHECK(must_change_password IN (0,1)),
                        password_changed_at TEXT,created_at TEXT NOT NULL,
                        password_hash TEXT NOT NULL)""",
                    "CREATE UNIQUE INDEX users_single_admin ON users(role) WHERE role='admin'",
                    """CREATE TABLE sessions(
                        token_hash TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        created_at TEXT NOT NULL,expires_at TEXT NOT NULL,revoked_at TEXT)""",
                    "CREATE INDEX sessions_user ON sessions(user_id)",
                    """CREATE TABLE login_attempts(key TEXT PRIMARY KEY,
                        attempts INTEGER NOT NULL,last_failed_at TEXT NOT NULL)""",
                ):
                    c.execute(statement)
                c.execute("PRAGMA user_version=1")
            if version < 2:
                c.execute("ALTER TABLE users ADD COLUMN first_name TEXT")
                c.execute("ALTER TABLE users ADD COLUMN last_name TEXT")
                c.execute("PRAGMA user_version=2")
            if version < 3:
                c.execute("DROP INDEX IF EXISTS users_single_admin")
                c.execute("PRAGMA user_version=3")
            c.commit()

    @contextmanager
    def transaction(self) -> Iterator[AuthRepositories]:
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                yield AuthRepositories(
                    SqliteUserRepository(c),
                    SqliteSessionRepository(c),
                    SqliteLoginAttemptsRepository(c),
                )
                c.commit()
            except BaseException:
                c.rollback()
                raise
