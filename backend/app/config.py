from __future__ import annotations

import os
from dataclasses import dataclass


def _int_env(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error


@dataclass(frozen=True)
class Settings:
    database_url: str
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "INFO"
    cors_origins: tuple[str, ...] = ()
    static_dir: str | None = None
    seed_default_junction: bool = True
    db_pool_max: int = 5
    tick_interval_ms: int = 500
    web_concurrency: int = 1


def get_settings() -> Settings:
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise ValueError("DATABASE_URL is required")
    if database_url.startswith("postgres://"):
        database_url = "postgresql://" + database_url[len("postgres://") :]

    static_dir = os.getenv("STATIC_DIR") or None
    origins = tuple(
        origin.strip()
        for origin in os.getenv("CORS_ORIGINS", "").split(",")
        if origin.strip()
    )
    settings = Settings(
        database_url=database_url,
        host=os.getenv("HOST", "0.0.0.0"),
        port=_int_env("PORT", 8000),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        cors_origins=origins,
        static_dir=static_dir,
        seed_default_junction=os.getenv("SEED_DEFAULT_JUNCTION", "true").lower() == "true",
        db_pool_max=_int_env("DB_POOL_MAX", 5),
        tick_interval_ms=_int_env("TICK_INTERVAL_MS", 500),
        web_concurrency=_int_env("WEB_CONCURRENCY", 1),
    )
    if settings.web_concurrency != 1:
        raise ValueError("WEB_CONCURRENCY must be 1: the in-process actor design requires one worker")
    if settings.db_pool_max < 1:
        raise ValueError("DB_POOL_MAX must be at least 1")
    if settings.tick_interval_ms < 50:
        raise ValueError("TICK_INTERVAL_MS must be at least 50")
    return settings
