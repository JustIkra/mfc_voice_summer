from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from auth.bootstrap import AuthSettings, build_auth_application
from auth.passwords import PasswordHasher
from call_analytics.web import create_app


def test_database_path_is_bound_at_app_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "configured.sqlite3"
    monkeypatch.setenv("VOICE_DB_PATH", str(database))
    app = create_app(require_auth=False)
    monkeypatch.setenv("VOICE_DB_PATH", str(tmp_path / "other.sqlite3"))

    with TestClient(app) as client:
        assert not database.exists()
        assert client.get("/api/calls").status_code == 200
        assert database.is_file()


def test_first_authorized_request_opens_empty_call_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "calls.sqlite3"
    monkeypatch.setenv("VOICE_DB_PATH", str(database))
    monkeypatch.setenv("VOICE_ARCHIVE_DIR", str(tmp_path / "archive"))
    monkeypatch.setenv("VOICE_AUTH_URL", "unused-with-embedded-auth")
    monkeypatch.delenv("VOICE_AUTH_REQUIRED", raising=False)
    password = "TestAdminPassword!42"
    auth = build_auth_application(
        AuthSettings(db_path=tmp_path / "auth.sqlite3", admin_initial_password=password),
        hasher=PasswordHasher(1000),
    )
    app = create_app(auth_service=auth.service)
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/api/calls").status_code == 401
        assert not database.exists()

        login = client.post("/api/auth/login", json={"username": "admin", "password": password})
        assert login.status_code == 200
        response = client.get("/api/calls")
        assert response.status_code == 200
        assert response.json()["items"] == []
        assert response.json()["total_items"] == 0
        assert database.is_file()
