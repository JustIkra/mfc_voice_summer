import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from auth.bootstrap import AuthSettings, build_auth_application
from auth.database import AuthDatabase
from auth.passwords import PasswordHasher


def test_version_one_migrates_in_place_preserving_credentials_sessions_and_attempts(tmp_path):
    path = tmp_path / "auth.sqlite3"
    now = datetime(2026, 11, 7, tzinfo=ZoneInfo("Europe/Moscow")).isoformat()
    encoded = PasswordHasher(1000).hash("DummyAdminPassword!42")
    with sqlite3.connect(path) as c:
        c.executescript("""
            CREATE TABLE users(id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL,
                role TEXT NOT NULL, is_blocked INTEGER NOT NULL,
                must_change_password INTEGER NOT NULL, password_changed_at TEXT,
                created_at TEXT NOT NULL, password_hash TEXT NOT NULL);
            CREATE UNIQUE INDEX users_single_admin ON users(role) WHERE role='admin';
            CREATE TABLE sessions(token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL
                REFERENCES users(id) ON DELETE CASCADE, created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL, revoked_at TEXT);
            CREATE INDEX sessions_user ON sessions(user_id);
            CREATE TABLE login_attempts(key TEXT PRIMARY KEY, attempts INTEGER NOT NULL,
                last_failed_at TEXT NOT NULL);
            PRAGMA user_version=1;
        """)
        c.execute(
            "INSERT INTO users VALUES(?,?,?,?,?,?,?,?)",
            ("admin-id", "admin", "admin", 0, 0, now, now, encoded),
        )
        c.execute("INSERT INTO sessions VALUES(?,?,?,?,?)", ("hash", "admin-id", now, now, None))
        c.execute("INSERT INTO login_attempts VALUES(?,?,?)", ("attempt", 3, now))
    database = AuthDatabase(path)
    database.migrate()
    database.migrate()
    with database.connect() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 2
        row = c.execute("SELECT * FROM users").fetchone()
        assert row["first_name"] is None and row["last_name"] is None
        assert row["password_hash"] == encoded
        assert tuple(c.execute("SELECT * FROM sessions").fetchone()) == (
            "hash",
            "admin-id",
            now,
            now,
            None,
        )
        assert tuple(c.execute("SELECT * FROM login_attempts").fetchone()) == ("attempt", 3, now)
    app = build_auth_application(AuthSettings(db_path=path), hasher=PasswordHasher(1000))
    assert app.service.login("admin", "DummyAdminPassword!42").payload["user"]["id"] == "admin-id"


def test_newer_database_version_is_rejected(tmp_path):
    database = AuthDatabase(tmp_path / "auth.sqlite3")
    with database.connect() as c:
        c.execute("PRAGMA user_version=3")
    with pytest.raises(ValueError, match="newer"):
        database.migrate()
