from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    postgres_db: str = "crate"
    postgres_host: str = "127.0.0.1"
    postgres_port: int = Field(default=54326, ge=1, le=65535)
    postgres_app_password: SecretStr = SecretStr("")
    postgres_migrator_password: SecretStr = SecretStr("")

    def database_url(self, *, user: Literal["crate_app", "crate_migrator"]) -> URL:
        if user == "crate_app":
            password = self.postgres_app_password.get_secret_value()
            variable = "POSTGRES_APP_PASSWORD"
        else:
            password = self.postgres_migrator_password.get_secret_value()
            variable = "POSTGRES_MIGRATOR_PASSWORD"
        if not password:
            raise ValueError(f"{variable} is required")
        return URL.create(
            "postgresql+psycopg",
            username=user,
            password=password,
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


class AppSettings(DatabaseSettings):
    app_environment: Literal["development", "production"] = "development"
    dev_auth_enabled: bool = False
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_proxy: SecretStr = SecretStr("")
    app_origin: str = "http://127.0.0.1:5173"
    init_data_max_age_seconds: int = Field(default=300, ge=1, le=3600)
    session_ttl_seconds: int = Field(default=3600, ge=60, le=86400)

    @model_validator(mode="after")
    def validate_auth_configuration(self):
        from urllib.parse import urlsplit

        origin = urlsplit(self.app_origin)
        if origin.scheme not in ("http", "https") or not origin.netloc or origin.path or origin.query or origin.fragment:
            raise ValueError("APP_ORIGIN must be an origin without a path")
        if self.dev_auth_enabled and (
            self.app_environment != "development"
            or not self.postgres_db.startswith("crate_dev_")
            or self.postgres_host not in {"127.0.0.1", "localhost"}
            or origin.hostname not in {"127.0.0.1", "localhost"}
        ):
            raise ValueError("Development authentication requires a separate local crate_dev_* database")
        if self.app_environment == "production" and (
            origin.scheme != "https" or not self.telegram_bot_token.get_secret_value()
        ):
            raise ValueError("Production requires HTTPS APP_ORIGIN and TELEGRAM_BOT_TOKEN")
        return self
