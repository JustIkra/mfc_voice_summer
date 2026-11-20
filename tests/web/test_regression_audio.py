from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from auth.domain import AuthError
from call_analytics.regression_audio import create_regression_app

URL = "/dev/regression/case-001"


class Verifier:
    def verify(self, token: str) -> dict[str, object]:
        if token in {"admin", "user"}:
            return {"user": {"role": token}}
        if token == "down":
            raise AuthError(503, "Auth unavailable")
        raise AuthError(401, "Invalid session")


def _client(tmp_path: Path, *, clock: int = 100) -> TestClient:
    return TestClient(create_regression_app(tmp_path, tmp_path, Verifier(), 200, now=lambda: clock))


@pytest.mark.parametrize("route", ["audio", "report"])
@pytest.mark.parametrize("token,status", [("", 401), ("junk", 401), ("user", 403), ("down", 503)])
def test_route_requires_current_admin(tmp_path, route, token, status):
    response = _client(tmp_path).get(f"{URL}/{route}", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"


def test_original_is_looked_up_without_ogg_fallback(tmp_path):
    client = _client(tmp_path)
    headers = {"Authorization": "Bearer admin"}
    (tmp_path / "case-001.ogg").write_bytes(b"OggS")
    assert client.get(f"{URL}/audio", headers=headers).status_code == 404
    wav = tmp_path / "case-001.wav"
    wav.write_bytes(b"RIFF\x04\x00\x00\x00WAVE")
    result = client.get(f"{URL}/audio", headers=headers)
    assert (result.status_code, result.headers["content-type"]) == (200, "audio/wav")
    assert result.content == wav.read_bytes()
    assert result.headers["cache-control"] == "no-store"
    wav.unlink()
    wav.symlink_to(tmp_path / "case-001.ogg")
    assert client.get(f"{URL}/audio", headers=headers).status_code == 404


def test_report_matches_case_and_scope_expires(tmp_path):
    client = _client(tmp_path)
    headers = {"Authorization": "Bearer admin"}
    (tmp_path / "case-001.json").write_text('{"example": 1}')
    (tmp_path / "case-002.json").write_text('{"example": 2}')
    result = client.get(f"{URL}/report", headers=headers)
    assert result.json() == {"example": 1}
    assert result.headers["cache-control"] == "no-store"
    assert client.get("/dev/regression/case-002/report", headers=headers).status_code == 404
    assert _client(tmp_path, clock=200).get(f"{URL}/report", headers=headers).status_code == 404
