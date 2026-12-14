from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from auth.bootstrap import AuthSettings, build_auth_application
from auth.domain import AuthError
from auth.passwords import PasswordHasher

ADMIN_PASSWORD = "DummyAdminPassword!42"
USER_PASSWORD = "DummyChangedPassword!42"


@pytest.fixture
def auth(tmp_path):
    clock = [datetime(2026, 11, 5, 12, tzinfo=ZoneInfo("Europe/Moscow"))]
    settings = AuthSettings(
        db_path=tmp_path / "auth.sqlite3", admin_initial_password=ADMIN_PASSWORD
    )
    application = build_auth_application(
        settings, clock=lambda: clock[0], hasher=PasswordHasher(1000)
    )
    return application, clock


def test_bootstrap_is_idempotent_and_never_exposes_password_material(auth) -> None:
    app, clock = auth
    admin = app.service.login(" ADMIN ", ADMIN_PASSWORD)
    assert admin.payload["password_change_required"] is False
    assert admin.payload["user"]["role"] == "admin"
    again = build_auth_application(
        app.settings, clock=lambda: clock[0], hasher=PasswordHasher(1000)
    )
    assert len(again.service.list_users(admin.token)) == 1
    assert "password_hash" not in repr(admin.payload)
    with app.database.connect() as c:
        assert ADMIN_PASSWORD not in str([tuple(row) for row in c.execute("SELECT * FROM users")])
        assert admin.token not in str([tuple(row) for row in c.execute("SELECT * FROM sessions")])


def test_temporary_first_change_exact_expiry_and_old_token_revocation(auth) -> None:
    app, clock = auth
    admin = app.service.login("admin", ADMIN_PASSWORD)
    created = app.service.create_user(admin.token, "demo.operator")
    assert created.user["status"] == "password_change_required"
    user = app.service.login("demo.operator", created.temporary_password)
    assert user.payload["authenticated"] is True
    assert user.payload["password_change_reason"] == "first_login"
    with pytest.raises(AuthError, match="Требуется смена пароля"):
        app.service.session(user.token, full_access=True)
    with pytest.raises(AuthError):
        app.service.change_password(
            user.token, created.temporary_password, created.temporary_password
        )
    changed = app.service.change_password(user.token, USER_PASSWORD, USER_PASSWORD)
    assert changed.payload["password_change_required"] is False
    with pytest.raises(AuthError):
        app.service.session(user.token)
    clock[0] += timedelta(days=60) - timedelta(microseconds=1)
    fresh = app.service.login("demo.operator", USER_PASSWORD)
    assert fresh.payload["password_change_required"] is False
    assert fresh.payload["password_warning"] is False
    assert fresh.payload["user"]["password_age_days"] == 59
    clock[0] += timedelta(microseconds=1)
    state = app.service.session(fresh.token).payload
    assert state["password_change_required"] is True
    assert state["password_change_reason"] == "expired"
    assert state["user"]["must_change_password"] is True
    assert state["user"]["password_expired"] is True
    assert state["user"]["password_age_days"] == 60
    assert state["user"]["status"] == "password_change_required"
    with pytest.raises(AuthError, match="Требуется смена пароля"):
        app.service.session(fresh.token, full_access=True)


@pytest.mark.parametrize("role", ["admin", "user"])
@pytest.mark.parametrize("remember_me", [False, True])
def test_age_gate_existing_session_and_rotation_preserve_remember_choice(auth, role, remember_me):
    app, clock = auth
    admin = app.service.login("admin", ADMIN_PASSWORD)
    username, password = "admin", ADMIN_PASSWORD
    if role == "user":
        created = app.service.create_user(admin.token, "aged.user")
        temporary = app.service.login("aged.user", created.temporary_password)
        app.service.change_password(temporary.token, USER_PASSWORD, USER_PASSWORD)
        username, password = "aged.user", USER_PASSWORD
    clock[0] += timedelta(days=60) - timedelta(hours=1)
    session = app.service.login(username, password, remember_me=remember_me)
    assert session.payload["password_change_required"] is False
    clock[0] += timedelta(hours=1)
    assert app.service.session(session.token).payload["password_change_reason"] == "expired"
    with pytest.raises(AuthError) as denied:
        app.service.session(session.token, full_access=True)
    assert denied.value.code == "password_change_required"
    with pytest.raises(AuthError) as current_required:
        app.service.change_password(
            session.token, "DifferentDummyPassword!42", "DifferentDummyPassword!42"
        )
    assert current_required.value.code == "current_password_required"
    changed = app.service.change_password(
        session.token, "DifferentDummyPassword!42", "DifferentDummyPassword!42", password
    )
    assert changed.payload["password_change_required"] is False
    assert changed.payload["user"]["is_blocked"] is False
    assert changed.payload["password_age_days"] == 0
    assert changed.cookie_max_age == (30 * 86400 if remember_me else None)
    with pytest.raises(AuthError):
        app.service.session(session.token)
    assert app.service.session(changed.token, full_access=True)


def test_remembered_session_has_fixed_expiry_and_logout_revokes_it(auth):
    app, clock = auth
    start = clock[0]
    session = app.service.login("admin", ADMIN_PASSWORD, remember_me=True)
    assert session.cookie_max_age == 30 * 86400
    clock[0] += timedelta(days=29)
    state = app.service.session(session.token, full_access=True)
    assert datetime.fromisoformat(state.payload["session_expires_at"]) == start + timedelta(days=30)
    assert state.cookie_max_age == 86400
    clock[0] += timedelta(days=1)
    with pytest.raises(AuthError) as expired:
        app.service.session(session.token)
    assert expired.value.status_code == 401
    session = app.service.login("admin", ADMIN_PASSWORD, remember_me=True)
    app.service.logout(session.token)
    with pytest.raises(AuthError):
        app.service.session(session.token)


def test_remember_choice_survives_temporary_password_change(auth):
    app, _ = auth
    admin = app.service.login("admin", ADMIN_PASSWORD)
    created = app.service.create_user(admin.token, "remembered.user")
    session = app.service.login("remembered.user", created.temporary_password, remember_me=True)
    changed = app.service.change_password(session.token, USER_PASSWORD, USER_PASSWORD)
    assert changed.cookie_max_age == 30 * 86400
    assert not changed.payload["password_change_required"]
    assert app.service.session(changed.token, full_access=True).cookie_max_age == 30 * 86400


@pytest.mark.parametrize("remember_me", [False, True])
def test_admin_crud_resets_blocks_and_deletes_revoke_sessions(auth, remember_me) -> None:
    app, _ = auth
    admin = app.service.login("admin", ADMIN_PASSWORD)
    created = app.service.create_user(admin.token, "demo.user")
    with pytest.raises(AuthError) as duplicate:
        app.service.create_user(admin.token, "DEMO.USER")
    assert duplicate.value.status_code == 409
    user = app.service.login("demo.user", created.temporary_password, remember_me=remember_me)
    uid = created.user["id"]
    reset = app.service.reset_password(admin.token, uid)
    assert reset.temporary_password != created.temporary_password
    with pytest.raises(AuthError):
        app.service.session(user.token)
    user = app.service.login("demo.user", reset.temporary_password, remember_me=remember_me)
    app.service.block_user(admin.token, uid, blocked=True)
    with pytest.raises(AuthError) as blocked:
        app.service.login("demo.user", reset.temporary_password)
    assert blocked.value.code == "user_blocked"
    with pytest.raises(AuthError):
        app.service.session(user.token)
    app.service.block_user(admin.token, uid, blocked=False)
    assert app.service.login(
        "demo.user", reset.temporary_password, remember_me=remember_me
    ).payload["password_change_required"]
    app.service.delete_user(admin.token, uid)
    assert len(app.service.list_users(admin.token)) == 1
    with pytest.raises(AuthError) as protected:
        app.service.delete_user(admin.token, admin.payload["user"]["id"])
    assert protected.value.code == "admin_protected"
    with pytest.raises(AuthError):
        app.service.block_user(admin.token, admin.payload["user"]["id"], blocked=True)


def test_nonadmin_cannot_manage_users_and_sessions_expire(auth) -> None:
    app, clock = auth
    admin = app.service.login("admin", ADMIN_PASSWORD)
    created = app.service.create_user(admin.token, "demo.user")
    user = app.service.login("demo.user", created.temporary_password)
    user = app.service.change_password(user.token, USER_PASSWORD, USER_PASSWORD)
    with pytest.raises(AuthError) as forbidden:
        app.service.list_users(user.token)
    assert forbidden.value.status_code == 403
    app.service.logout(user.token)
    with pytest.raises(AuthError):
        app.service.session(user.token)
    clock[0] += timedelta(hours=12)
    with pytest.raises(AuthError):
        app.service.session(admin.token)


def test_bootstrap_requires_secret_and_accepts_coordinator_hex_hash(tmp_path) -> None:
    settings = AuthSettings(db_path=tmp_path / "auth.sqlite3")
    with pytest.raises(ValueError, match="bootstrap"):
        build_auth_application(settings, hasher=PasswordHasher(1000))
    encoded = PasswordHasher(1000).hash(ADMIN_PASSWORD)
    app = build_auth_application(
        AuthSettings(db_path=settings.db_path, admin_password_hash=encoded),
        hasher=PasswordHasher(1000),
    )
    assert app.service.login("admin", ADMIN_PASSWORD).payload["user"]["role"] == "admin"


def test_additional_admin_requires_first_change_and_has_existing_admin_permissions(auth):
    app, _ = auth
    primary = app.service.login("admin", ADMIN_PASSWORD)
    created = app.service.create_user(primary.token, "backup.admin", role="admin")
    assert created.user["role"] == "admin"
    backup = app.service.login("backup.admin", created.temporary_password)
    with pytest.raises(AuthError):
        app.service.list_users(backup.token)
    backup = app.service.change_password(backup.token, USER_PASSWORD, USER_PASSWORD)
    assert len(app.service.list_users(backup.token)) == 2
    assert app.service.create_user(backup.token, "ordinary.user").user["role"] == "user"
    for target in [primary.payload["user"]["id"], created.user["id"]]:
        with pytest.raises(AuthError) as protected:
            app.service.delete_user(backup.token, target)
        assert protected.value.code == "admin_protected"
    with pytest.raises(AuthError):
        app.service.create_user(backup.token, "invalid.role", role="owner")


def test_admin_can_reset_own_password_and_old_sessions_are_revoked(auth) -> None:
    app, _ = auth
    admin = app.service.login("admin", ADMIN_PASSWORD)
    other = app.service.login("admin", ADMIN_PASSWORD)
    credentials = app.service.reset_password(admin.token, admin.payload["user"]["id"])
    assert credentials.user["must_change_password"] is True
    assert credentials.user["role"] == "admin"
    for token in (admin.token, other.token):
        with pytest.raises(AuthError) as revoked:
            app.service.session(token)
        assert revoked.value.status_code == 401
    with pytest.raises(AuthError):
        app.service.login("admin", ADMIN_PASSWORD)
    temporary = app.service.login("admin", credentials.temporary_password)
    assert temporary.payload["password_change_required"] is True
    with pytest.raises(AuthError):
        app.service.list_users(temporary.token)
    changed = app.service.change_password(temporary.token, USER_PASSWORD, USER_PASSWORD)
    assert changed.payload["password_change_required"] is False
    assert app.service.list_users(changed.token)[0]["role"] == "admin"
