"""Configuration management for Wann Relay Server using Pydantic Settings."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_DEV_JWT_SECRET = "wann-jarvis-dev-only-hs256-secret-key-please-rotate-2026!"


class Settings(BaseSettings):
    """Environment-driven settings for Wann Relay Server."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "Wann Jarvis Relay Server"
    app_version: str = "1.0.0"
    environment: Literal["development", "staging", "production", "test"] = "development"

    host: str = "0.0.0.0"
    port: int = Field(default=8000, ge=1, le=65535)
    relay_public_url: str = "ws://localhost:8000"

    jwt_secret_key: str = Field(default=DEFAULT_DEV_JWT_SECRET, min_length=32)
    jwt_algorithm: Literal["HS256"] = "HS256"
    jwt_issuer: str = "wann-jarvis-relay"
    jwt_mobile_expire_days: int = Field(default=90, ge=1, le=3650)
    jwt_agent_expire_days: int = Field(default=365, ge=1, le=3650)

    pair_ttl_seconds: int = Field(default=120, ge=10, le=600)
    claim_rate_limit_max_failures: int = Field(default=5, ge=1, le=100)
    claim_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)

    sqlite_db_path: str = "./data/wann_relay.db"
    cors_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:3000",
            "http://localhost:8080",
            "http://127.0.0.1:8000",
        ]
    )
    ws_max_message_bytes: int = Field(default=1_048_576, ge=4096, le=16_777_216)
    trust_proxy_headers: bool = False
    log_level: str = "INFO"

    @model_validator(mode="after")
    def _enforce_production_secret(self) -> Settings:
        if self.environment == "production" and self.jwt_secret_key == DEFAULT_DEV_JWT_SECRET:
            raise ValueError(
                "JWT_SECRET_KEY must be explicitly configured with a unique >=32-byte secret in production."
            )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached default Settings loaded from environment / .env file."""
    return Settings()
