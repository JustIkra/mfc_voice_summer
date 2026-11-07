from __future__ import annotations

import json
from email.message import Message
from urllib.error import URLError

import pytest

from auth.domain import AuthError
from auth.gateway import HttpAuthGateway

TOKEN = "x" * 43


class Upstream:
    def __init__(self, payload, status=200):
        self.status = status
        self.body = json.dumps(payload).encode()
        self.headers = Message()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self, size):
        return self.body[:size]


@pytest.mark.parametrize("token", ["", "x", "x\nInjected", "é" * 43])
def test_invalid_tokens_are_rejected_before_network(monkeypatch, token) -> None:
    gateway = HttpAuthGateway("http://auth-api:8104")
    monkeypatch.setattr(
        gateway.opener, "open", lambda *a, **k: pytest.fail("Invalid token forwarded")
    )
    with pytest.raises(AuthError) as error:
        gateway.verify(token)
    assert error.value.status_code == 401


@pytest.mark.parametrize(
    "payload", [[], {}, {"authenticated": True, "password_change_required": False}]
)
def test_malformed_verification_never_opens_access(monkeypatch, payload) -> None:
    gateway = HttpAuthGateway("http://auth-api:8104")
    monkeypatch.setattr(gateway.opener, "open", lambda *a, **k: Upstream(payload))
    with pytest.raises(AuthError):
        gateway.verify(TOKEN)


def test_valid_session_is_verified_against_fixed_internal_endpoint(monkeypatch) -> None:
    gateway = HttpAuthGateway("http://auth-api:8104")
    payload = {
        "authenticated": True,
        "password_change_required": False,
        "user": {"id": "dummy", "role": "user", "status": "active", "is_blocked": False},
    }

    def respond(request, **kwargs):
        assert request.full_url == "http://auth-api:8104/api/auth/verify"
        assert request.get_header("Authorization") == f"Bearer {TOKEN}"
        return Upstream(payload)

    monkeypatch.setattr(gateway.opener, "open", respond)
    assert gateway.verify(TOKEN) == payload


def test_unavailable_auth_fails_closed_without_exposing_transport_details(monkeypatch) -> None:
    gateway = HttpAuthGateway("http://auth-api:8104")

    def offline(*args, **kwargs):
        raise URLError("sensitive internal transport detail")

    monkeypatch.setattr(gateway.opener, "open", offline)
    with pytest.raises(AuthError) as error:
        gateway.verify(TOKEN)
    assert error.value.status_code == 503
    assert "sensitive" not in str(error.value)
