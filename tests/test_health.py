import os

import pytest
from fastapi.testclient import TestClient

from game.backend.main import app


@pytest.fixture
def offline_client(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("POSTGRES_APP_PASSWORD", "test-value")
    monkeypatch.setenv("POSTGRES_HOST", "127.0.0.1")
    monkeypatch.setenv("POSTGRES_PORT", "1")
    with TestClient(app) as client:
        yield client


def test_liveness_is_independent_of_postgres(offline_client: TestClient) -> None:
    response = offline_client.get("/api/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_returns_503_when_postgres_is_unavailable(offline_client: TestClient) -> None:
    response = offline_client.get("/api/health/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


@pytest.mark.integration
@pytest.mark.skipif(os.environ.get("CRATE_TEST_DATABASE") != "1", reason="local PostgreSQL required")
def test_readiness_uses_the_migrated_postgres_database() -> None:
    with TestClient(app) as client:
        response = client.get("/api/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
