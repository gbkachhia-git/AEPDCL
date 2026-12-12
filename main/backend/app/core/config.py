"""Application configuration (env + .env). Infra/secrets only — thresholds live in DB `app_settings`."""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    env: str = "dev"
    app_name: str = "DISCOM Grid Intelligence Platform"
    version: str = "0.1.0"

    database_url: str = "postgresql+psycopg://postgres@127.0.0.1:55432/discom_main"
    sql_echo: bool = False
    db_pool_size: int = 10
    db_max_overflow: int = 20

    jwt_secret: str = "dev-only-change-me-please-use-32+bytes-secret"
    jwt_alg: str = "HS256"
    access_token_minutes: int = 480
    refresh_token_days: int = 7

    cors_origins: str = "http://localhost:3000,http://localhost:5173,http://localhost:5174"

    auto_create_schema: bool = True  # dev; docker runs `alembic upgrade head` then sets this False
    seed_on_start: bool = True
    seed_default_password: str = "Demo@12345"

    log_level: str = "INFO"
    log_json: bool = True

    login_max_failures: int = 5
    login_lock_minutes: int = 15

    # defaults seeded into app_settings (editable later in /admin/config)
    sim_base_url: str = "http://127.0.0.1:8001/api/v1"
    sim_api_key: str = "sim-demo-key-change-me"
    mqtt_host: str = "127.0.0.1"
    mqtt_port: int = 1883
    mqtt_username: str = ""
    mqtt_password: str = ""

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
