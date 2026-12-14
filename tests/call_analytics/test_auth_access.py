from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from auth.bootstrap import AuthSettings, build_auth_application
from auth.passwords import PasswordHasher
from call_analytics.web import create_app


def test_embedded_auth_supports_explicit_http_fixture_cookie_mode(tmp_path) -> None:
    auth = build_auth_application(
        AuthSettings(
            db_path=tmp_path / "auth.sqlite3", admin_initial_password="DummyAdminPassword!42"
        ),
        hasher=PasswordHasher(1000),
    )
    with TestClient(create_app(auth_service=auth.service, auth_cookie_secure=False)) as client:
        response = client.post(
            "/api/auth/login", json={"username": "admin", "password": "DummyAdminPassword!42"}
        )
        assert response.status_code == 200
        assert client.get("/api/auth/session").status_code == 200


@pytest.mark.parametrize(
    "path",
    [
        "/api/dashboard/summary",
        "/api/dashboard/events",
        "/api/calls",
        "/api/calls/cdr:42/report",
        "/api/calls/cdr:42/report.pdf",
        "/api/calls/cdr:42/audio",
        "/api/operators",
        "/api/sync/status",
    ],
)
def test_all_analytics_endpoints_require_full_session(tmp_path, path) -> None:
    now = datetime(2026, 11, 5, tzinfo=ZoneInfo("Europe/Moscow"))
    auth = build_auth_application(
        AuthSettings(
            db_path=tmp_path / "auth.sqlite3", admin_initial_password="DummyAdminPassword!42"
        ),
        clock=lambda: now,
        hasher=PasswordHasher(1000),
    )
    admin = auth.service.login("admin", "DummyAdminPassword!42")
    created = auth.service.create_user(admin.token, "demo.user")
    partial = auth.service.login("demo.user", created.temporary_password)

    def forbidden_factory():
        pytest.fail("Unauthorized request initialized dashboard dependencies")

    with TestClient(
        create_app(forbidden_factory, auth_service=auth.service, require_auth=True),
        base_url="https://testserver",
    ) as client:
        assert client.get(path).status_code == 401
        response = client.get(path, headers={"Authorization": f"Bearer {partial.token}"})
        assert response.status_code == 403
        assert response.json()["code"] == "password_change_required"
        assert client.get("/health").status_code == 200
        assert client.get("/").status_code == 200
        assert (
            client.get(
                "/api/auth/session", headers={"Authorization": f"Bearer {partial.token}"}
            ).status_code
            == 200
        )


@pytest.mark.parametrize("path", ["/api/calls", "/api/dashboard/summary", "/api/operators"])
def test_password_age_redirect_gate_blocks_analytics_until_change(tmp_path, path) -> None:
    from datetime import timedelta

    now = [datetime(2026, 11, 5, tzinfo=ZoneInfo("Europe/Moscow"))]
    auth = build_auth_application(
        AuthSettings(
            db_path=tmp_path / "auth.sqlite3", admin_initial_password="DummyAdminPassword!42"
        ),
        clock=lambda: now[0],
        hasher=PasswordHasher(1000),
    )
    now[0] += timedelta(days=60)
    app = create_app(auth_service=auth.service)

    def data_route():
        return {"ok": True}

    app.router.routes[:] = [
        route for route in app.router.routes if getattr(route, "path", None) != path
    ]
    app.add_api_route(path, data_route, methods=["GET"])
    with TestClient(app, base_url="https://testserver") as client:
        state = client.post(
            "/api/auth/login", json={"username": "admin", "password": "DummyAdminPassword!42"}
        ).json()
        assert state["password_change_required"]
        response = client.get(path)
        assert response.status_code == 403
        assert response.json()["code"] == "password_change_required"
        changed = client.post(
            "/api/auth/change-password",
            json={
                "current_password": "DummyAdminPassword!42",
                "new_password": "DummyChangedPassword!42",
                "confirm_password": "DummyChangedPassword!42",
            },
            headers={"X-CSRF-Token": state["csrf_token"]},
        )
        assert changed.status_code == 200
        assert not changed.json()["password_change_required"]
        assert client.get(path).json() == {"ok": True}
