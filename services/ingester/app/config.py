from __future__ import annotations
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Core
    langledger_env: str = "development"
    langledger_log_level: str = "INFO"
    langledger_api_key: str = "ll-dev-change-me"

    # DB
    database_url: str = "postgresql+asyncpg://langledger:langledger@localhost:5432/langledger"

    # Ingester
    ingester_host: str = "0.0.0.0"
    ingester_port: int = 8000
    ingester_cors_origins: str = "http://localhost:5173,http://localhost:5174"
    ingester_max_payload_mb: int = 1
    ingester_rate_limit_per_minute: int = 600

    # Anchor
    anchor_backend: str = "none"  # none|fabric|hedera|ethl2

    # Merkle anchoring
    merkle_anchor_enabled: bool = False
    merkle_anchor_interval_minutes: int = 10
    merkle_anchor_public_backend: str = "hedera"

    # Fabric anchor
    fabric_firefly_url: str = "http://localhost:5000"
    fabric_firefly_namespace: str = "default"
    fabric_channel: str = "langledger-channel"
    fabric_chaincode: str = "langledger-cc"
    fabric_request_timeout_seconds: int = 30

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.ingester_cors_origins.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
