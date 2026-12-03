import tomllib
from pathlib import Path

import yaml


def test_auth_service_is_private_healthchecked_and_receives_bootstrap_settings() -> None:
    services = yaml.safe_load(Path("compose.yaml").read_text())["services"]
    auth = services.get("auth-api")
    assert auth is not None
    assert "8104" in auth["command"] and "auth.web:app" in auth["command"]
    assert not auth.get("ports")
    assert auth["healthcheck"]["test"]
    assert auth["environment"]["VOICE_AUTH_DB_PATH"] == "/data/db/auth.sqlite3"
    assert "env_file" not in auth
    for variable in ("VOICE_AUTH_ADMIN_PASSWORD_HASH", "VOICE_AUTH_ADMIN_INITIAL_PASSWORD"):
        assert auth["environment"][variable] == f"${{{variable}:-}}"
        for service in services.values():
            if ".env" in service.get("env_file", []):
                assert service["environment"][variable] == ""
    assert services["web"]["environment"]["VOICE_AUTH_URL"] == "http://auth-api:8104"
    assert services["web"]["environment"]["VOICE_AUTH_REQUIRED"] == "yes"
    assert services["web"]["depends_on"]["auth-api"]["condition"] == "service_healthy"


def test_auth_package_is_in_offline_runtime_and_proxy_routes_are_split() -> None:
    project = tomllib.loads(Path("pyproject.toml").read_text())
    assert "src/auth" in project["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"]
    dockerfile = Path("docker/web/Dockerfile.runtime").read_text()
    assert "COPY src/auth /usr/local/lib/python3.12/site-packages/auth" in dockerfile
    assert "/usr/local/lib/python3.12/site-packages/auth" in dockerfile.split("COPY src", 1)[0]
    nginx = Path("docker/nginx/production.conf").read_text()
    assert "location /api/auth/" in nginx and "proxy_pass http://auth-api:8104" in nginx
    assert "location = /api/auth/verify" in nginx
    assert "location = /api/auth/verify/" in nginx
    assert "limit_req_zone" in nginx
