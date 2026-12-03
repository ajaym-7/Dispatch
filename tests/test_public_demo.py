from collections.abc import Sequence
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.websockets import WebSocket

from app.public_demo import app

client = TestClient(app)
_SAFE_ROUTE_PATHS = {
    "/static",
    "/",
    "/health",
    "/api/replay",
    "/api/reset",
    "/api/metrics",
}


def _assert_safe_routes(routes: Sequence[object]) -> None:
    active_routes = [
        route
        for route in routes
        if isinstance(route, (Mount, Route, WebSocketRoute))
    ]
    assert len(active_routes) == len(routes)
    assert {route.path for route in active_routes} == _SAFE_ROUTE_PATHS


def test_public_demo_exposes_only_replay_safe_endpoints() -> None:
    assert app.openapi_url is None
    _assert_safe_routes(app.routes)
    assert client.get("/").status_code == 200
    page = client.get("/").text
    assert "order-99999" in page
    assert "PENDING refund proposal" in page
    assert "no approve or shop-action route" in page
    assert client.get("/static/public-demo.css").status_code == 200
    assert client.get("/static/public-demo.js").status_code == 200
    assert client.get("/openapi.json").status_code == 404
    assert client.post("/approvals/example/approve").status_code == 404
    assert client.post("/webhooks/email").status_code == 404


def test_public_demo_safety_check_rejects_websocket_routes() -> None:
    async def unsafe_endpoint(websocket: WebSocket) -> None:
        await websocket.close()

    with pytest.raises(AssertionError):
        _assert_safe_routes(
            [*app.routes, WebSocketRoute("/unsafe", endpoint=unsafe_endpoint)]
        )


def test_public_demo_safety_check_rejects_unexpected_route_types() -> None:
    with pytest.raises(AssertionError):
        _assert_safe_routes([*app.routes, object()])


def test_public_replay_is_deterministic_and_never_executes_actions() -> None:
    first = client.post("/api/replay")
    second = client.post("/api/replay")

    assert first.status_code == 200
    assert first.json()["mode"] == "replay"
    assert first.json()["classification"]["intent"] == "refund"
    assert first.json()["classification"]["identity_verified"] is True
    assert first.json()["classification"]["order_id"] == "order-99999"
    assert first.json()["draft_reply"] == second.json()["draft_reply"]
    assert first.json()["provider_calls"] == second.json()["provider_calls"]
    assert first.json()["policy_check"]["eligible"] is True
    assert first.json()["policy_check"]["approval_required"] is True
    assert first.json()["proposal"]["action_type"] == "refund"
    assert first.json()["proposal"]["status"] == "pending"
    assert first.json()["proposal_count"] == 1
    assert first.json()["execution_enabled"] is False
    assert first.json()["real_email_sent"] is False


def test_reset_is_stateless_and_metrics_are_synthetic() -> None:
    reset = client.post("/api/reset")
    metrics = client.get("/api/metrics")

    assert reset.status_code == 200
    assert reset.json()["persistence"] == "replay business state not persisted"
    assert "future host may retain access logs" in reset.json()["message"]
    assert metrics.status_code == 200
    assert metrics.json()["total"] == 60
    assert "Synthetic test split" in metrics.json()["note"]


def test_demo_edge_limits_api_requests_by_client_ip() -> None:
    config = (
        Path(__file__)
        .resolve()
        .parents[1]
        .joinpath("deploy", "public-demo", "nginx.conf")
        .read_text(encoding="utf-8")
    )

    assert "limit_req_zone $binary_remote_addr" in config
    assert "rate=10r/m" in config
    assert "limit_req_status 429" in config
    assert "client_max_body_size 4k" in config
