"""Runtime configuration (environment driven). No third-party settings library required."""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache


def _env(name: str, default: str) -> str:
    v = os.environ.get(name)
    return default if v is None or v == "" else v


def _bool(name: str, default: bool) -> bool:
    return _env(name, "true" if default else "false").strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    database_url: str
    mqtt_enabled: bool
    mqtt_host: str
    mqtt_port: int
    mqtt_username: str
    mqtt_password: str
    mqtt_prefix: str
    jwt_secret: str
    jwt_expire_minutes: int
    api_key: str
    autostart: bool
    seed_on_start: bool
    seed_history_days: int
    ring_buffer_size: int
    cors_origins: list[str]
    log_level: str
    sim_seed: int
    version: str = "1.0.0"


@lru_cache
def get_settings() -> Settings:
    return Settings(
        database_url=_env("SIM_DATABASE_URL", "postgresql+psycopg://postgres@127.0.0.1:55432/discom_sim"),
        mqtt_enabled=_bool("SIM_MQTT_ENABLED", True),
        mqtt_host=_env("MQTT_HOST", "127.0.0.1"),
        mqtt_port=int(_env("MQTT_PORT", "1883")),
        mqtt_username=_env("MQTT_USERNAME", ""),
        mqtt_password=_env("MQTT_PASSWORD", ""),
        mqtt_prefix=_env("SIM_MQTT_PREFIX", "discom").strip("/"),
        jwt_secret=_env("SIM_JWT_SECRET", "dev-only-sim-secret-change-me-0123456789abcdef"),
        jwt_expire_minutes=int(_env("SIM_JWT_EXPIRE_MINUTES", "480")),
        api_key=_env("SIM_API_KEY", "sim-demo-key-change-me"),
        autostart=_bool("SIM_AUTOSTART", False),
        seed_on_start=_bool("SIM_SEED_ON_START", True),
        seed_history_days=int(_env("SIM_SEED_HISTORY_DAYS", "14")),
        ring_buffer_size=int(_env("SIM_RING_BUFFER_SIZE", "100000")),
        cors_origins=[o.strip() for o in _env("SIM_CORS_ORIGINS", "*").split(",") if o.strip()],
        log_level=_env("SIM_LOG_LEVEL", "INFO"),
        sim_seed=int(_env("SIM_SEED", "20261111")),
    )


def reset_settings_cache() -> None:
    get_settings.cache_clear()
