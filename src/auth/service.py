from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import datetime, timedelta

from auth.domain import (
    REMEMBERED_SESSION_LIFETIME,
    AuthError,
    AuthSession,
    Credentials,
    Role,
    Session,
    User,
    normalize_name,
)
from auth.passwords import PasswordHasher, PasswordPolicy, normalize_username, temporary_password
from auth.ports import AuthRepositories


def valid_session_token(token: str) -> bool:
    return len(token) == 43 and token.isascii() and all(c.isalnum() or c in "-_" for c in token)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_token(token: str) -> str:
    return hmac.new(token.encode(), b"mfc-auth-csrf-v1", hashlib.sha256).hexdigest()


class AuthService:
    def __init__(
        self,
        transactions: Callable[[], AbstractContextManager[AuthRepositories]],
        hasher: PasswordHasher,
        policy: PasswordPolicy,
        clock: Callable[[], datetime],
        session_hours: int = 12,
    ) -> None:
        self.transactions, self.hasher, self.policy, self.clock = (
            transactions,
            hasher,
            policy,
            clock,
        )
        self.session_lifetime = timedelta(hours=session_hours)
        self._dummy_hash = hasher.hash(secrets.token_urlsafe(24))

    def bootstrap(
        self,
        username: str,
        initial_password: str | None,
        encoded_hash: str | None,
        force_change: bool = False,
    ) -> None:
        with self.transactions() as repositories:
            existing = repositories.users.list()
            if existing:
                if not any(user.role == "admin" for user in existing):
                    raise ValueError("Auth bootstrap: existing database has no administrator")
                return
            if not encoded_hash and not initial_password:
                raise ValueError("Auth bootstrap requires administrator hash or initial password")
            if encoded_hash and not self.hasher.valid_encoding(encoded_hash):
                raise ValueError("Auth bootstrap hash format is invalid")
            if initial_password:
                self.policy.validate(initial_password)
                if encoded_hash and not self.hasher.verify(initial_password, encoded_hash):
                    raise ValueError("Auth bootstrap hash and initial password disagree")
            password_hash = encoded_hash or self.hasher.hash(initial_password or "")
            now = self.clock()
            repositories.users.save(
                User(
                    secrets.token_urlsafe(12),
                    normalize_username(username),
                    "admin",
                    False,
                    force_change,
                    now,
                    now,
                    password_hash,
                )
            )

    def login(self, username: str, password: str, *, remember_me: bool = False) -> AuthSession:
        try:
            username = normalize_username(username)
        except AuthError:
            username = ""
        key = token_hash(username)
        now = self.clock()
        error: AuthError | None = None
        grant: AuthSession | None = None
        with self.transactions() as repositories:
            failures = repositories.attempts.count(key, now - timedelta(minutes=15))
            if failures >= 10:
                error = AuthError(
                    429, "Слишком много попыток входа. Повторите позже", "rate_limited"
                )
            else:
                if failures == 0:
                    repositories.attempts.clear(key)
                user = repositories.users.by_username(username)
                valid = self.hasher.verify(
                    password, user.password_hash if user else self._dummy_hash
                )
                if not valid or user is None:
                    repositories.attempts.fail(key, now)
                    error = AuthError(401, "Неверный логин или пароль")
                elif user.is_blocked:
                    error = AuthError(
                        403, "Доступ заблокирован. Обратитесь к администратору", "user_blocked"
                    )
                else:
                    repositories.attempts.clear(key)
                    grant = self._create_session(repositories, user, now, remember_me=remember_me)
        if error:
            raise error
        assert grant is not None
        return grant

    def session(self, token: str, *, full_access: bool = False) -> AuthSession:
        with self.transactions() as repositories:
            user, session = self._actor(repositories, token, full_access=full_access)
            return self._grant(token, user, session)

    def logout(self, token: str) -> None:
        with self.transactions() as repositories:
            repositories.sessions.revoke(token_hash(token), self.clock())

    def change_password(
        self,
        token: str,
        new_password: str,
        confirm_password: str,
        current_password: str | None = None,
    ) -> AuthSession:
        if new_password != confirm_password:
            raise AuthError(422, "Пароли не совпадают", "passwords_mismatch")
        self.policy.validate(new_password)
        with self.transactions() as repositories:
            user, previous_session = self._actor(repositories, token)
            if not user.must_change_password and not current_password:
                raise AuthError(422, "Введите текущий пароль", "current_password_required")
            if current_password is not None and not self.hasher.verify(
                current_password, user.password_hash
            ):
                raise AuthError(401, "Неверный текущий пароль", "current_password_invalid")
            if self.hasher.verify(new_password, user.password_hash):
                raise AuthError(
                    422, "Новый пароль должен отличаться от текущего", "password_reuse_forbidden"
                )
            now = self.clock()
            user = replace(
                user,
                password_hash=self.hasher.hash(new_password),
                must_change_password=False,
                password_changed_at=now,
            )
            repositories.users.save(user)
            repositories.sessions.revoke_user(user.id, now)
            return self._create_session(
                repositories, user, now, remember_me=previous_session.remember_me
            )

    def list_users(self, token: str) -> list[dict[str, object]]:
        with self.transactions() as repositories:
            self._actor(repositories, token, admin=True, full_access=True)
            return [user.public(self.clock()) for user in repositories.users.list()]

    def create_user(
        self,
        token: str,
        username: str,
        *,
        first_name: str | None = None,
        last_name: str | None = None,
        role: Role = "user",
    ) -> Credentials:
        if role not in {"user", "admin"}:
            raise AuthError(422, "Недопустимая роль", "invalid_role")
        username = normalize_username(username)
        with self.transactions() as repositories:
            self._actor(repositories, token, admin=True, full_access=True)
            if repositories.users.by_username(username):
                raise AuthError(409, "Логин уже занят", "username_taken")
            password = temporary_password()
            now = self.clock()
            user = User(
                secrets.token_urlsafe(12),
                username,
                role,
                False,
                True,
                None,
                now,
                self.hasher.hash(password),
                normalize_name(first_name),
                normalize_name(last_name),
            )
            repositories.users.save(user)
            return Credentials(user.public(now), password)

    def update_profile(self, token: str, fields: dict[str, str | None]) -> dict[str, object]:
        with self.transactions() as repositories:
            user, _ = self._actor(repositories, token, full_access=True)
            return self._save_profile(repositories, user, fields)

    def update_user(
        self, token: str, user_id: str, fields: dict[str, str | None]
    ) -> dict[str, object]:
        with self.transactions() as repositories:
            self._actor(repositories, token, admin=True, full_access=True)
            user = repositories.users.by_id(user_id)
            if user is None:
                raise AuthError(404, "Пользователь не найден", "user_not_found")
            return self._save_profile(repositories, user, fields)

    def _save_profile(
        self, repositories: AuthRepositories, user: User, fields: dict[str, str | None]
    ) -> dict[str, object]:
        if fields.keys() - {"first_name", "last_name"}:
            raise AuthError(422, "Проверьте заполнение полей", "invalid_request")
        user = replace(
            user,
            first_name=normalize_name(fields["first_name"])
            if "first_name" in fields
            else user.first_name,
            last_name=normalize_name(fields["last_name"])
            if "last_name" in fields
            else user.last_name,
        )
        repositories.users.save(user)
        return user.public(self.clock())

    def reset_password(self, token: str, user_id: str) -> Credentials:
        with self.transactions() as repositories:
            user = self._managed_user(repositories, token, user_id, protect_admin=False)
            password = temporary_password()
            user = replace(
                user,
                password_hash=self.hasher.hash(password),
                must_change_password=True,
                password_changed_at=None,
            )
            repositories.users.save(user)
            repositories.sessions.revoke_user(user_id, self.clock())
            return Credentials(user.public(self.clock()), password)

    def block_user(self, token: str, user_id: str, *, blocked: bool) -> dict[str, object]:
        with self.transactions() as repositories:
            user = self._managed_user(repositories, token, user_id)
            user = replace(user, is_blocked=blocked)
            repositories.users.save(user)
            if blocked:
                repositories.sessions.revoke_user(user_id, self.clock())
            return user.public(self.clock())

    def delete_user(self, token: str, user_id: str) -> None:
        with self.transactions() as repositories:
            self._managed_user(repositories, token, user_id)
            repositories.users.delete(user_id)

    def _managed_user(
        self,
        repositories: AuthRepositories,
        token: str,
        user_id: str,
        *,
        protect_admin: bool = True,
    ) -> User:
        self._actor(repositories, token, admin=True, full_access=True)
        user = repositories.users.by_id(user_id)
        if user is None:
            raise AuthError(404, "Пользователь не найден", "user_not_found")
        if protect_admin and user.role == "admin":
            raise AuthError(403, "Действие недоступно для администратора", "admin_protected")
        return user

    def _actor(
        self,
        repositories: AuthRepositories,
        token: str,
        *,
        admin: bool = False,
        full_access: bool = False,
    ) -> tuple[User, Session]:
        if not valid_session_token(token):
            raise AuthError(401, "Требуется вход в систему", "not_authenticated")
        session = repositories.sessions.get(token_hash(token))
        now = self.clock()
        if session is None or session.revoked_at is not None or session.expires_at <= now:
            raise AuthError(401, "Требуется вход в систему", "not_authenticated")
        user = repositories.users.by_id(session.user_id)
        if user is None:
            raise AuthError(401, "Требуется вход в систему", "not_authenticated")
        if user.is_blocked:
            raise AuthError(403, "Доступ заблокирован. Обратитесь к администратору", "user_blocked")
        if full_access and user.change_reason(now):
            raise AuthError(403, "Требуется смена пароля", "password_change_required")
        if admin and user.role != "admin":
            raise AuthError(403, "Недостаточно прав", "forbidden")
        return user, session

    def _create_session(
        self,
        repositories: AuthRepositories,
        user: User,
        now: datetime,
        *,
        remember_me: bool = False,
    ) -> AuthSession:
        token = secrets.token_urlsafe(32)
        lifetime = REMEMBERED_SESSION_LIFETIME if remember_me else self.session_lifetime
        session = Session(token_hash(token), user.id, now, now + lifetime)
        repositories.sessions.save(session)
        return self._grant(token, user, session)

    def _grant(self, token: str, user: User, session: Session) -> AuthSession:
        now = self.clock()
        public = user.public(now)
        return AuthSession(
            token,
            {
                "authenticated": True,
                "user": public,
                "role": user.role,
                "password_change_required": user.change_reason(now) is not None,
                "password_change_reason": user.change_reason(now),
                "password_expires_at": public["password_expires_at"],
                "password_expired": public["password_expired"],
                "password_warning": public["password_warning"],
                "password_age_days": public["password_age_days"],
                "password_changed_at": public["password_changed_at"],
                "session_expires_at": session.expires_at.isoformat(),
                "csrf_token": csrf_token(token),
            },
            cookie_max_age=max(0, int((session.expires_at - now).total_seconds()))
            if session.remember_me
            else None,
        )
