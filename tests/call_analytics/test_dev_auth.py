from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import httpx2 as httpx
from fastapi.testclient import TestClient

from auth.bootstrap import AuthSettings, build_auth_application
from auth.passwords import PasswordHasher
from call_analytics.dev_web import create_dev_app


def test_local_auth_lifecycle_gates_proxy_without_forwarding_local_credentials(tmp_path) -> None:
    auth = build_auth_application(
        AuthSettings(
            db_path=tmp_path / "auth.sqlite3",
            admin_initial_password="DummyAdminPassword!42",
            session_hours=1,
        ),
        clock=lambda: datetime(2026, 11, 5, tzinfo=ZoneInfo("Europe/Moscow")),
        hasher=PasswordHasher(1000),
    )
    forwarded = []

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"{}"

    def handler(request):
        forwarded.append(request)
        assert "cookie" not in request.headers
        assert "authorization" not in request.headers
        assert "x-csrf-token" not in request.headers
        return httpx.Response(200, stream=Body(), headers={"content-type": "application/json"})

    app = create_dev_app(transport=httpx.MockTransport(handler), auth_service=auth.service)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        assert client.get("/api/calls").status_code == 401
        assert not forwarded
        login = client.post(
            "/api/auth/login", json={"username": "admin", "password": "DummyAdminPassword!42"}
        )
        assert login.status_code == 200
        assert "Max-Age" not in login.headers["set-cookie"]
        assert client.get("/api/calls").status_code == 200
        csrf = {"X-CSRF-Token": login.json()["csrf_token"]}
        created = client.post(
            "/api/auth/users", json={"username": "demo.user"}, headers=csrf
        ).json()
        assert "temporary_password" in created
        assert len(forwarded) == 1
        partial = client.post(
            "/api/auth/login",
            json={"username": "demo.user", "password": created["temporary_password"]},
        )
        assert partial.json()["password_change_required"]
        assert client.get("/api/calls").json()["code"] == "password_change_required"
        assert len(forwarded) == 1
        changed = client.post(
            "/api/auth/change-password",
            json={
                "new_password": "DummyUserPassword!42",
                "confirm_password": "DummyUserPassword!42",
            },
            headers={"X-CSRF-Token": partial.json()["csrf_token"]},
        )
        assert changed.status_code == 200
        assert client.get("/api/calls").status_code == 200
        assert len(forwarded) == 2


def test_dev_profiles_password_warning_and_reset_share_auth_contract(tmp_path) -> None:
    from datetime import timedelta

    now = [datetime(2026, 11, 5, tzinfo=ZoneInfo("Europe/Moscow"))]
    auth = build_auth_application(
        AuthSettings(
            db_path=tmp_path / "auth.sqlite3", admin_initial_password="DummyAdminPassword!42"
        ),
        clock=lambda: now[0],
        hasher=PasswordHasher(1000),
    )
    forwarded = []

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"{}"

    def handler(request):
        forwarded.append(request)
        return httpx.Response(200, stream=Body(), headers={"content-type": "application/json"})

    with TestClient(
        create_dev_app(transport=httpx.MockTransport(handler), auth_service=auth.service),
        base_url="http://127.0.0.1",
        client=("127.0.0.1", 50000),
    ) as client:
        now[0] += timedelta(days=60)
        state = client.post(
            "/api/auth/login", json={"username": "admin", "password": "DummyAdminPassword!42"}
        ).json()
        assert state["password_change_required"]
        assert state["password_change_reason"] == "expired"
        for path in ("/api/calls", "/api/dashboard/summary"):
            assert client.get(path).status_code == 403
        assert not forwarded
        response = client.post(
            "/api/auth/change-password",
            json={
                "current_password": "DummyAdminPassword!42",
                "new_password": "DummyNewAdminPassword!42",
                "confirm_password": "DummyNewAdminPassword!42",
            },
            headers={"X-CSRF-Token": state["csrf_token"]},
        )
        assert response.status_code == 200
        state = response.json()
        assert not state["password_change_required"]
        headers = {"X-CSRF-Token": state["csrf_token"]}
        assert client.get("/api/auth/me").json()["user"]["password_expired"] is False
        assert (
            client.patch(
                "/api/auth/profile", json={"first_name": " Админ "}, headers=headers
            ).json()["first_name"]
            == "Админ"
        )
        for path in ("/api/calls", "/api/dashboard/summary"):
            assert client.get(path).status_code == 200
        created = client.post(
            "/api/auth/users",
            json={"username": "profile.user", "last_name": " Фамилия "},
            headers=headers,
        ).json()
        uid = created["user"]["id"]
        assert created["user"]["last_name"] == "Фамилия"
        assert (
            client.patch(
                f"/api/auth/users/{uid}", json={"first_name": " Имя "}, headers=headers
            ).json()["first_name"]
            == "Имя"
        )
        assert len(forwarded) == 2
        user = auth.service.login("profile.user", created["temporary_password"])
        password = "DummyPermanentPassword!42"
        user = auth.service.change_password(user.token, password, password)
        reset = client.post(f"/api/auth/users/{uid}/reset-password", headers=headers).json()
        assert reset["user"]["password_change_required"] is True
        assert reset["user"]["first_name"] == "Имя"
        assert (
            client.get("/api/calls", headers={"Authorization": f"Bearer {user.token}"}).status_code
            == 401
        )
        partial = client.post(
            "/api/auth/login",
            json={"username": "profile.user", "password": reset["temporary_password"]},
        ).json()
        assert client.get("/api/calls").json()["code"] == "password_change_required"
        changed = client.post(
            "/api/auth/change-password",
            json={"new_password": password, "confirm_password": password},
            headers={"X-CSRF-Token": partial["csrf_token"]},
        )
        assert changed.status_code == 200
        assert changed.json()["password_warning"] is False
        assert client.get("/api/calls").status_code == 200
