from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from auth.bootstrap import AuthSettings, build_auth_application
from auth.passwords import PasswordHasher
from auth.web import create_app

PASSWORD = "DummyAdministrator!42"


@pytest.fixture
def auth_client(tmp_path):
    now = [datetime(2026, 11, 5, tzinfo=ZoneInfo("Europe/Moscow"))]
    settings = AuthSettings(db_path=tmp_path / "auth.sqlite3", admin_initial_password=PASSWORD)
    application = build_auth_application(
        settings, clock=lambda: now[0], hasher=PasswordHasher(1000)
    )
    with TestClient(
        create_app(service=application.service), base_url="https://testserver"
    ) as client:
        yield client, application, now


def login(client, username="admin", password=PASSWORD):
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200
    return response


def test_login_cookies_csrf_and_no_password_material_in_list(auth_client) -> None:
    client, _, _ = auth_client
    assert client.get("/api/auth/session").status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": "bad"}).json() == {
        "detail": "Неверный логин или пароль"
    }
    response = login(client)
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    assert response.headers["cache-control"] == "no-store"
    assert client.post("/api/auth/users", json={"username": "demo.operator"}).status_code == 403
    assert (
        client.post(
            "/api/auth/users", json={"username": "demo.operator"}, headers={"X-CSRF-Token": b"\xff"}
        ).status_code
        == 403
    )
    headers = {"X-CSRF-Token": response.json()["csrf_token"]}
    created = client.post("/api/auth/users", json={"username": "demo.operator"}, headers=headers)
    assert created.status_code == 201
    assert created.headers["cache-control"] == "no-store"
    assert "temporary_password" in created.json()
    assert "password_hash" not in client.get("/api/auth/users").text
    assert "temporary_password" not in client.get("/api/auth/users").text
    assert (
        client.post(
            "/api/auth/users", json={"username": "demo.operator"}, headers=headers
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/auth/users", json={"username": "demo.admin", "role": "owner"}, headers=headers
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/auth/users",
            json={"username": "other.user"},
            headers={**headers, "Origin": "https://evil.example"},
        ).status_code
        == 403
    )


def test_partial_session_cannot_verify_until_password_changed_and_token_is_rotated(
    auth_client,
) -> None:
    client, app, _ = auth_client
    admin = app.service.login("admin", PASSWORD)
    created = app.service.create_user(admin.token, "demo.user")
    response = login(client, "demo.user", created.temporary_password)
    assert response.json()["password_change_reason"] == "first_login"
    old_cookie = client.cookies.get("mfc_session")
    assert client.get("/api/auth/verify").json()["code"] == "password_change_required"
    assert client.get("/api/auth/users").status_code == 403
    changed = client.post(
        "/api/auth/change-password",
        json={"new_password": "DummyNewPassword!42", "confirm_password": "DummyNewPassword!42"},
        headers={"X-CSRF-Token": response.json()["csrf_token"]},
    )
    assert changed.status_code == 200
    assert not changed.json()["password_change_required"]
    assert client.cookies.get("mfc_session") != old_cookie
    assert client.get("/api/auth/verify").status_code == 200
    assert (
        client.get(
            "/api/auth/session", headers={"Authorization": f"Bearer {old_cookie}"}
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/auth/logout", headers={"X-CSRF-Token": changed.json()["csrf_token"]}
        ).status_code
        == 204
    )
    assert client.get("/api/auth/session").status_code == 401


def test_admin_http_actions_and_60_day_session_status(auth_client) -> None:
    client, _app, now = auth_client
    state = login(client).json()
    headers = {"X-CSRF-Token": state["csrf_token"]}
    uid = client.post("/api/auth/users", json={"username": "demo.user"}, headers=headers).json()[
        "user"
    ]["id"]
    reset = client.post(f"/api/auth/users/{uid}/reset-password", headers=headers)
    assert reset.status_code == 200 and reset.json()["temporary_password"]
    assert (
        client.post(f"/api/auth/users/{uid}/block", headers=headers).json()["status"] == "blocked"
    )
    assert (
        client.post(f"/api/auth/users/{uid}/unblock", headers=headers).json()["status"]
        == "password_change_required"
    )
    admin_id = state["user"]["id"]
    for action in ("block", "unblock"):
        assert (
            client.post(f"/api/auth/users/{admin_id}/{action}", headers=headers).status_code == 403
        )
    assert client.delete(f"/api/auth/users/{admin_id}", headers=headers).status_code == 403
    assert client.delete(f"/api/auth/users/{uid}", headers=headers).status_code == 204
    now[0] += timedelta(days=60)
    expired = login(client).json()
    assert expired["password_change_required"]
    assert expired["password_change_reason"] == "expired"
    assert client.get("/api/auth/verify").status_code == 403
    for path in ("/api/auth/session", "/api/auth/me"):
        state = client.get(path).json()
        assert state["user"]["password_expired"] is True
        assert state["user"]["password_expires_at"] == expired["password_expires_at"]
    assert (
        client.patch(
            "/api/auth/profile",
            json={"first_name": "Admin"},
            headers={"X-CSRF-Token": expired["csrf_token"]},
        ).status_code
        == 403
    )
    assert client.get("/api/auth/users").status_code == 403


@pytest.mark.parametrize("remember_me", [False, True])
def test_login_retention_cookie_matches_server_and_rotation(auth_client, remember_me):
    client, _, now = auth_client
    response = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": PASSWORD, "remember_me": remember_me},
    )
    assert response.status_code == 200
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=lax" in cookie
    if remember_me:
        assert "Max-Age=2592000" in cookie
    else:
        assert "Max-Age" not in cookie and "expires=" not in cookie.lower()
    expected = now[0] + (timedelta(days=30) if remember_me else timedelta(hours=12))
    assert datetime.fromisoformat(response.json()["session_expires_at"]) == expected
    changed = client.post(
        "/api/auth/change-password",
        json={
            "current_password": PASSWORD,
            "new_password": "DifferentDummyPassword!42",
            "confirm_password": "DifferentDummyPassword!42",
        },
        headers={"X-CSRF-Token": response.json()["csrf_token"]},
    )
    assert changed.status_code == 200
    assert ("Max-Age=2592000" in changed.headers["set-cookie"]) is remember_me
    assert datetime.fromisoformat(changed.json()["session_expires_at"]) == expected


@pytest.mark.parametrize("value", ["true", 1, None, []])
def test_remember_option_requires_a_boolean(auth_client, value):
    client, _, _ = auth_client
    assert (
        client.post(
            "/api/auth/login",
            json={"username": "admin", "password": PASSWORD, "remember_me": value},
        ).status_code
        == 422
    )


def test_normal_login_replaces_remembered_cookie_without_persisting(auth_client):
    client, _, _ = auth_client
    assert (
        client.post(
            "/api/auth/login", json={"username": "admin", "password": PASSWORD, "remember_me": True}
        ).status_code
        == 200
    )
    response = login(client)
    assert "Max-Age" not in response.headers["set-cookie"]
    assert "expires=" not in response.headers["set-cookie"].lower()


@pytest.mark.parametrize("current", [None, "IncorrectDummyPassword!42"])
def test_expired_password_change_failure_keeps_partial_session(auth_client, current):
    client, _, now = auth_client
    now[0] += timedelta(days=60)
    state = login(client).json()
    response = client.post(
        "/api/auth/change-password",
        json={
            "current_password": current,
            "new_password": "DifferentDummyPassword!42",
            "confirm_password": "DifferentDummyPassword!42",
        },
        headers={"X-CSRF-Token": state["csrf_token"]},
    )
    assert response.status_code == (422 if current is None else 401)
    assert client.get("/api/auth/session").json()["password_change_reason"] == "expired"
    assert client.get("/api/auth/verify").status_code == 403


def test_http_additional_admin_role_and_no_user_escalation(auth_client):
    client, _, _ = auth_client
    state = login(client).json()
    headers = {"X-CSRF-Token": state["csrf_token"]}
    response = client.post(
        "/api/auth/users", json={"username": "backup.admin", "role": "admin"}, headers=headers
    )
    assert response.status_code == 201
    created = response.json()
    assert created["user"]["role"] == "admin"
    assert (
        client.post(
            "/api/auth/users", json={"username": "invalid.role", "role": "owner"}, headers=headers
        ).status_code
        == 422
    )
    assert (
        client.patch("/api/auth/profile", json={"role": "admin"}, headers=headers).status_code
        == 422
    )
    backup = login(client, "backup.admin", created["temporary_password"]).json()
    assert (
        client.post(
            "/api/auth/users",
            json={"username": "too.early", "role": "admin"},
            headers={"X-CSRF-Token": backup["csrf_token"]},
        ).status_code
        == 403
    )
    changed = client.post(
        "/api/auth/change-password",
        json={
            "new_password": "DummyBackupPassword!42",
            "confirm_password": "DummyBackupPassword!42",
        },
        headers={"X-CSRF-Token": backup["csrf_token"]},
    ).json()
    assert client.get("/api/auth/users").status_code == 200
    ordinary = client.post(
        "/api/auth/users",
        json={"username": "ordinary.user"},
        headers={"X-CSRF-Token": changed["csrf_token"]},
    ).json()
    assert ordinary["user"]["role"] == "user"
    partial = login(client, "ordinary.user", ordinary["temporary_password"]).json()
    full = client.post(
        "/api/auth/change-password",
        json={
            "new_password": "DummyOrdinaryPassword!42",
            "confirm_password": "DummyOrdinaryPassword!42",
        },
        headers={"X-CSRF-Token": partial["csrf_token"]},
    ).json()
    assert (
        client.post(
            "/api/auth/users",
            json={"username": "escalated.user", "role": "admin"},
            headers={"X-CSRF-Token": full["csrf_token"]},
        ).status_code
        == 403
    )


def test_profiles_create_patch_permissions_and_validation(auth_client) -> None:
    client, app, _ = auth_client
    state = login(client).json()
    headers = {"X-CSRF-Token": state["csrf_token"]}
    created = client.post(
        "/api/auth/users",
        json={"username": "named.user", "first_name": "  Иван  ", "last_name": " Петров "},
        headers=headers,
    )
    assert created.status_code == 201
    user = created.json()["user"]
    assert (user["first_name"], user["last_name"]) == ("Иван", "Петров")
    uid = user["id"]
    admin_id = state["user"]["id"]
    for target in (uid, admin_id):
        updated = client.patch(
            f"/api/auth/users/{target}", json={"first_name": " Новое "}, headers=headers
        )
        assert updated.status_code == 200
        assert updated.json()["first_name"] == "Новое"
    assert client.get("/api/auth/me").json()["user"]["first_name"] == "Новое"
    assert client.get("/api/auth/users").json()[1]["last_name"] == "Петров"
    assert client.patch("/api/auth/profile", json={"first_name": "X"}).status_code == 403
    assert (
        client.patch("/api/auth/profile", json={"role": "user"}, headers=headers).status_code == 422
    )
    for body in ({"last_name": "x" * 129}, {"first_name": 123}):
        assert client.patch("/api/auth/profile", json=body, headers=headers).status_code == 422
    assert (
        client.patch(
            "/api/auth/users/missing", json={"first_name": "X"}, headers=headers
        ).status_code
        == 404
    )
    state = login(client, "named.user", created.json()["temporary_password"]).json()
    headers = {"X-CSRF-Token": state["csrf_token"]}
    assert client.patch("/api/auth/profile", json={}, headers=headers).status_code == 403
    changed = client.post(
        "/api/auth/change-password",
        json={
            "new_password": "DummyPermanentPassword!42",
            "confirm_password": "DummyPermanentPassword!42",
        },
        headers=headers,
    )
    assert changed.status_code == 200
    headers = {"X-CSRF-Token": changed.json()["csrf_token"]}
    updated = client.patch("/api/auth/profile", json={"last_name": "  "}, headers=headers)
    assert updated.status_code == 200
    assert updated.json()["first_name"] == "Новое"
    assert updated.json()["last_name"] is None
    assert updated.headers["cache-control"] == "no-store"
    assert (
        client.patch(
            f"/api/auth/users/{admin_id}", json={"first_name": "X"}, headers=headers
        ).status_code
        == 403
    )
    restarted = build_auth_application(app.settings, hasher=PasswordHasher(1000))
    persisted = restarted.service.login("named.user", "DummyPermanentPassword!42").payload["user"]
    assert persisted["first_name"] == "Новое" and persisted["last_name"] is None


@pytest.mark.parametrize(
    "current,code,status",
    [
        (None, "current_password_required", 422),
        ("", "current_password_required", 422),
        ("wrong", "current_password_invalid", 401),
        (PASSWORD, "password_reuse_forbidden", 422),
    ],
)
def test_permanent_password_change_requires_current_and_keeps_failed_session(
    auth_client, current, code, status
) -> None:
    client, _, _ = auth_client
    state = login(client).json()
    old_cookie = client.cookies.get("mfc_session")
    password = PASSWORD if current == PASSWORD else "DummyNewPassword!42"
    body = {"new_password": password, "confirm_password": password}
    if current is not None:
        body["current_password"] = current
    response = client.post(
        "/api/auth/change-password", json=body, headers={"X-CSRF-Token": state["csrf_token"]}
    )
    assert response.status_code == status
    assert response.json()["code"] == code
    assert client.cookies.get("mfc_session") == old_cookie
    assert client.get("/api/auth/verify").status_code == 200


def test_permanent_password_can_change_early_and_resets_warning(auth_client) -> None:
    client, _, now = auth_client
    now[0] += timedelta(days=61)
    state = login(client).json()
    assert state["password_warning"] and state["password_change_required"]
    password = "DummyNewPassword!42"
    response = client.post(
        "/api/auth/change-password",
        json={"current_password": PASSWORD, "new_password": password, "confirm_password": password},
        headers={"X-CSRF-Token": state["csrf_token"]},
    )
    assert response.status_code == 200
    state = response.json()
    assert state["password_warning"] is False
    assert state["user"]["password_age_days"] == 0
    assert state["user"]["password_changed_at"] == now[0].isoformat()
    response = client.post(
        "/api/auth/change-password",
        json={"current_password": password, "new_password": PASSWORD, "confirm_password": PASSWORD},
        headers={"X-CSRF-Token": state["csrf_token"]},
    )
    assert response.status_code == 200


@pytest.mark.parametrize("field", ["first_name", "last_name"])
def test_profile_name_length_is_checked_after_trimming_and_null_clears(auth_client, field):
    client, _, _ = auth_client
    headers = {"X-CSRF-Token": login(client).json()["csrf_token"]}
    response = client.patch(
        "/api/auth/profile", json={field: "  " + "Я" * 128 + "  "}, headers=headers
    )
    assert response.status_code == 200
    assert response.json()[field] == "Я" * 128
    response = client.patch("/api/auth/profile", json={field: None}, headers=headers)
    assert response.status_code == 200
    assert response.json()[field] is None


def test_invalid_new_password_preserves_permanent_credentials(auth_client):
    client, _, _ = auth_client
    state = login(client).json()
    response = client.post(
        "/api/auth/change-password",
        json={"current_password": PASSWORD, "new_password": "short", "confirm_password": "short"},
        headers={"X-CSRF-Token": state["csrf_token"]},
    )
    assert response.status_code == 422
    assert client.get("/api/auth/verify").status_code == 200
    assert login(client).status_code == 200


def test_admin_http_self_reset_requires_new_login_and_temporary_password_change(
    auth_client,
) -> None:
    client, _, _ = auth_client
    state = login(client).json()
    path = f"/api/auth/users/{state['user']['id']}/reset-password"
    assert client.post(path).status_code == 403
    reset = client.post(path, headers={"X-CSRF-Token": state["csrf_token"]})
    assert reset.status_code == 200
    assert reset.headers["cache-control"] == "no-store"
    assert reset.json()["user"]["must_change_password"] is True
    assert client.get("/api/auth/session").status_code == 401
    assert client.get("/api/auth/users").status_code == 401
    state = login(client, password=reset.json()["temporary_password"]).json()
    assert state["password_change_required"] is True
    assert client.get("/api/auth/users").status_code == 403
    changed = client.post(
        "/api/auth/change-password",
        json={
            "new_password": "DummyNewAdminPassword!42",
            "confirm_password": "DummyNewAdminPassword!42",
        },
        headers={"X-CSRF-Token": state["csrf_token"]},
    )
    assert changed.status_code == 200
    assert not changed.json()["password_change_required"]
    assert client.get("/api/auth/users").status_code == 200
