from __future__ import annotations

import httpx2 as httpx
import uvicorn

from call_analytics.dev_web import create_dev_app
from tests.call_analytics.test_web import build_client


def create_preview():
    fixture_app = build_client().app
    return create_dev_app(
        transport=httpx.ASGITransport(app=fixture_app),
        require_auth=False,
    )


if __name__ == "__main__":
    uvicorn.run(create_preview(), host="127.0.0.1", port=3000, proxy_headers=False)
