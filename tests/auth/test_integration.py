from fastapi.testclient import TestClient

from auth.gateway import AuthProxyResponse, HttpAuthGateway
from call_analytics.web import create_app


def test_web_auth_proxy_uses_the_same_configured_gateway_as_verification(monkeypatch) -> None:
    origins = []

    def forward(self, method, path, body=None, headers=None):
        origins.append(self.base_url)
        return AuthProxyResponse(200, b'{"authenticated":true}', [("Cache-Control", "no-store")])

    monkeypatch.setattr(HttpAuthGateway, "forward", forward)
    gateway = HttpAuthGateway("http://configured-auth:8104")
    with TestClient(create_app(auth_verifier=gateway)) as client:
        assert client.get("/api/auth/session").status_code == 200
    assert origins == ["http://configured-auth:8104"]


def test_web_auth_proxy_forwards_patch_profile_and_user_edits(monkeypatch) -> None:
    forwarded = []

    def forward(self, method, path, body=None, headers=None):
        forwarded.append((method, path, body, headers))
        return AuthProxyResponse(200, b'{"first_name":"Test"}', [])

    monkeypatch.setattr(HttpAuthGateway, "forward", forward)
    with TestClient(create_app(auth_verifier=HttpAuthGateway("http://auth:8104"))) as client:
        for path in ("/api/auth/profile", "/api/auth/users/other"):
            response = client.patch(
                path, json={"first_name": "Test"}, headers={"Authorization": "Bearer token"}
            )
            assert response.status_code == 200
            assert forwarded[-1][0:2] == ("PATCH", path)
            assert forwarded[-1][3]["Authorization"] == "Bearer token"
