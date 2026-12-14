import hashlib
import hmac
import json
import os
import time
from urllib.parse import urlencode

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from game.backend.auth import validate_init_data
from game.backend.config import AppSettings, DatabaseSettings
from game.backend.main import app
from game.bot.__main__ import launch_keyboard


TOKEN = "123456789:synthetic-test-secret"


def signed(user_id=9007199254740990, timestamp=None):
    fields = {"auth_date": str(int(time.time()) if timestamp is None else timestamp),
              "user": json.dumps({"id": user_id, "first_name": "Test", "role": "admin"})}
    message = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, message.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def test_telegram_signature_time_and_duplicate_fields():
    raw = signed(timestamp=1000)
    assert validate_init_data(raw, TOKEN, 300, now=1100)["id"] == 9007199254740990
    for data, now in ((raw, 1400), (raw, 900), (raw + "&auth_date=1000", 1100),
                      (raw.replace("Test", "Fake"), 1100), (signed(user_id=True, timestamp=1000), 1100)):
        with pytest.raises(HTTPException) as error:
            validate_init_data(data, TOKEN, 300, now=now)
        assert error.value.status_code == 401


def test_dev_auth_requires_separate_database_and_production_configuration():
    for config in ({"postgres_db": "crate", "dev_auth_enabled": True},
                   {"postgres_db": "crate_dev_test", "dev_auth_enabled": True, "app_environment": "production"}):
        with pytest.raises(ValueError):
            AppSettings(_env_file=None, **config)
    assert launch_keyboard("https://example.test").inline_keyboard[0][0].web_app.url == "https://example.test"


@pytest.mark.integration
@pytest.mark.skipif(os.environ.get("CRATE_TEST_IMPORT_DATABASE") != "1", reason="isolated database required")
def test_accounts_sessions_roles_and_logout(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("DEV_AUTH_ENABLED", "false")
    monkeypatch.setenv("APP_ORIGIN", "https://crate.example.test")
    monkeypatch.setenv("APP_ENVIRONMENT", "development")
    engine = create_engine(DatabaseSettings().database_url(user="crate_migrator"))
    origin = {"Origin": "https://crate.example.test"}
    try:
        with TestClient(app, base_url=origin["Origin"]) as client:
            assert client.get("/api/me").status_code == 401
            assert client.post("/api/auth/telegram", json={"init_data": signed()}).status_code == 403
            assert client.post("/api/auth/dev", headers=origin).status_code == 404
            response = client.post("/api/auth/telegram", headers=origin, json={"init_data": signed()})
            assert response.status_code == 200
            identity = response.json()
            assert identity["role"] == "user"
            assert identity["telegram_user_id"] == "9007199254740990"
            cookie = response.headers["set-cookie"].lower()
            assert all(flag in cookie for flag in ("httponly", "secure", "samesite=strict", "path=/api"))
            assert client.get("/api/me").json() == identity
            assert client.get("/api/admin/access").status_code == 403
            with app.state.database.begin() as connection:
                with pytest.raises(ProgrammingError), connection.begin_nested():
                    connection.execute(text("UPDATE game.users SET role='admin' WHERE id=:id"),
                                       {"id": int(identity["id"])})
            assert client.post("/api/auth/telegram", headers=origin,
                               json={"init_data": signed(), "role": "admin"}).status_code == 422
            assert client.post("/api/auth/telegram", headers=origin,
                               json={"init_data": signed()}).json()["id"] == identity["id"]
            with engine.begin() as connection:
                connection.execute(text("UPDATE game.users SET role='admin' WHERE id=:id"), {"id": int(identity["id"])})
            assert client.get("/api/admin/access").status_code == 200
            with engine.begin() as connection:
                connection.execute(text("UPDATE game.users SET role='user' WHERE id=:id"), {"id": int(identity["id"])})
            assert client.get("/api/admin/access").status_code == 403
            with engine.begin() as connection:
                connection.execute(text("UPDATE game.sessions SET expires_at = now() - interval '1 second'"))
            assert client.get("/api/me").status_code == 401
            assert client.post("/api/auth/telegram", headers=origin,
                               json={"init_data": signed()}).status_code == 200
            assert client.post("/api/auth/logout", headers=origin).status_code == 204
            assert client.get("/api/me").status_code == 401
    finally:
        engine.dispose()
