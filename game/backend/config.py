from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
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
