from pathlib import Path
from runpy import run_path
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient


def test_script_serves_protected_dashboard_on_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    servers: list[uvicorn.Config] = []

    def serve(app: str, **options: Any) -> None:
        servers.append(uvicorn.Config(app, ws="none", log_config=None, **options))

    monkeypatch.setattr(uvicorn, "run", serve)
    run_path(str(Path(__file__).parents[1] / "src/main.py"), run_name="__main__")

    assert len(servers) == 1
    config = servers[0]
    assert (config.host, config.port) == ("127.0.0.1", 8000)
    assert not config.proxy_headers
    config.load()
    with TestClient(config.loaded_app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get("/").status_code == 200
        assert client.get("/api/calls").status_code == 401
