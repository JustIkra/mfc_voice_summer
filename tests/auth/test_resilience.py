from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from auth.bootstrap import AuthSettings, build_auth_application
from auth.domain import AuthError
from auth.passwords import PasswordHasher

PASSWORD = "DummyAdminPassword!42"


def test_concurrent_bootstrap_creates_exactly_one_protected_admin(tmp_path) -> None:
    settings = AuthSettings(db_path=tmp_path / "auth.sqlite3", admin_initial_password=PASSWORD)

    def build(_):
        return build_auth_application(settings, hasher=PasswordHasher(1000))

    with ThreadPoolExecutor(max_workers=2) as pool:
        applications = list(pool.map(build, range(2)))
    app = applications[0]
    admin = app.service.login("admin", PASSWORD)
    assert len(app.service.list_users(admin.token)) == 1
    assert settings.db_path.stat().st_mode & 0o777 == 0o600


def test_first_change_can_be_required_for_bootstrap_and_attempt_limit_expires(tmp_path) -> None:
    now = [datetime(2026, 11, 5, tzinfo=ZoneInfo("Europe/Moscow"))]
    settings = AuthSettings(
        db_path=tmp_path / "auth.sqlite3", admin_initial_password=PASSWORD, admin_force_change=True
    )
    app = build_auth_application(settings, hasher=PasswordHasher(1000), clock=lambda: now[0])
    grant = app.service.login("admin", PASSWORD)
    assert grant.payload["password_change_reason"] == "first_login"
    for _ in range(10):
        with pytest.raises(AuthError) as bad:
            app.service.login("missing.user", "wrong")
        assert bad.value.status_code == 401
    with pytest.raises(AuthError) as limited:
        app.service.login("missing.user", "wrong")
    assert limited.value.status_code == 429
    now[0] += timedelta(minutes=16)
    with pytest.raises(AuthError) as retry:
        app.service.login("missing.user", "wrong")
    assert retry.value.status_code == 401
