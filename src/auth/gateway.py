from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from auth.domain import AuthError
from auth.service import AuthService, valid_session_token


class AuthVerifier(Protocol):
    def verify(self, token: str) -> dict[str, object]: ...


class LocalAuthVerifier:
    def __init__(self, service: AuthService) -> None:
        self.service = service

    def verify(self, token: str) -> dict[str, object]:
        return self.service.session(token, full_access=True).payload


@dataclass(frozen=True)
class AuthProxyResponse:
    status: int
    body: bytes
    headers: list[tuple[str, str]]


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: object, code: int, msg: str, headers: object, newurl: str
    ) -> None:
        return None


class HttpAuthGateway:
    def __init__(self, base_url: str, *, timeout: float = 3) -> None:
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Auth API URL must be an HTTP(S) origin")
        self.base_url, self.timeout = base_url.rstrip("/"), timeout
        self.opener = build_opener(ProxyHandler({}), _NoRedirect())

    def forward(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> AuthProxyResponse:
        if not path.startswith("/api/auth/") or ".." in path.split("/"):
            raise AuthError(404, "Маршрут не найден")
        request = Request(self.base_url + path, method=method, data=body, headers=headers or {})
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                return self._response(
                    response.status, response.read(1048577), list(response.headers.items())
                )
        except HTTPError as error:
            try:
                return self._response(error.code, error.read(1048577), list(error.headers.items()))
            finally:
                error.close()
        except (URLError, TimeoutError, OSError) as error:
            raise AuthError(503, "Сервис авторизации недоступен", "auth_unavailable") from error

    @staticmethod
    def _response(status: int, body: bytes, headers: list[tuple[str, str]]) -> AuthProxyResponse:
        if len(body) > 1048576 or 300 <= status < 400:
            raise AuthError(503, "Сервис авторизации недоступен", "auth_unavailable")
        safe = {"content-type", "set-cookie", "cache-control", "retry-after", "www-authenticate"}
        return AuthProxyResponse(
            status, body, [(key, value) for key, value in headers if key.lower() in safe]
        )

    def verify(self, token: str) -> dict[str, object]:
        if not valid_session_token(token):
            raise AuthError(401, "Требуется вход в систему", "not_authenticated")
        response = self.forward(
            "GET", "/api/auth/verify", headers={"Authorization": f"Bearer {token}"}
        )
        try:
            payload = json.loads(response.body)
        except (ValueError, UnicodeError) as error:
            raise AuthError(503, "Сервис авторизации недоступен", "auth_unavailable") from error
        if not isinstance(payload, dict):
            raise AuthError(503, "Сервис авторизации недоступен", "auth_unavailable")
        if response.status != 200:
            if response.status in {401, 403}:
                raise AuthError(
                    response.status,
                    str(payload.get("detail", "Доступ запрещён")),
                    str(payload.get("code", "not_authenticated")),
                )
            raise AuthError(503, "Сервис авторизации недоступен", "auth_unavailable")
        if (
            payload.get("authenticated") is not True
            or payload.get("password_change_required") is not False
        ):
            raise AuthError(403, "Требуется смена пароля", "password_change_required")
        user = payload.get("user")
        if (
            not isinstance(user, dict)
            or user.get("role") not in {"admin", "user"}
            or user.get("status") != "active"
            or user.get("is_blocked") is not False
            or not isinstance(user.get("id"), str)
            or not user["id"]
        ):
            raise AuthError(503, "Сервис авторизации недоступен", "auth_unavailable")
        return {str(key): value for key, value in payload.items()}
