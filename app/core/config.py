from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration loaded from environment variables or `.env`."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./facecheckin.db"

    jwt_secret: str
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    access_token_expire_minutes: int = Field(default=30, gt=0)

    similarity_threshold: float = 0.40
    embedding_model: str = "buffalo_s"

    max_upload_mb: int = 5

    # Inference concurrency bulkhead (disabled by default for backward compatibility)
    inference_bulkhead_enabled: bool = False
    inference_max_concurrent: int = Field(default=2, gt=0)
    inference_wait_ms: int = Field(default=1000, ge=0)

    # Kiosk device authentication and rate limiting (disabled by default)
    require_device_key: bool = False
    rate_limit_enabled: bool = False
    rate_limit_requests: int = Field(default=30, gt=0)
    rate_limit_window_seconds: int = Field(default=60, gt=0)

    # Database connection pool and readiness probe tuning
    db_pool_size: int = Field(default=5, gt=0)
    db_max_overflow: int = Field(default=10, ge=0)
    db_pool_timeout_seconds: int = Field(default=10, gt=0)
    ready_check_timeout_seconds: float = Field(default=2.0, gt=0)


@lru_cache
def get_settings() -> Settings:
    return Settings()
