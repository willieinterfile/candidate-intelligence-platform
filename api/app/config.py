from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="", extra="ignore")

    database_url: str = "postgresql+psycopg://cip:cip@localhost:5432/cip"
    redis_url: str = "redis://localhost:6379/0"

    s3_endpoint: str = "http://localhost:9000"
    s3_access_key: str = "cip"
    s3_secret_key: str = "cip"
    s3_bucket: str = "cip-documents"
    s3_region: str = "us-east-1"  # MinIO ignores this; Azure shim uses it later

    anthropic_api_key: str = ""
    cip_model: str = "claude-sonnet-5"

    session_secret: str = "dev-only-change-me"
    session_ttl_seconds: int = 60 * 60 * 8
    session_cookie: str = "cip_session"

    cip_retention_config: str = "config/retention.yml"

    # When true, the pipeline runs but the gateway returns a canned response
    # instead of calling Claude — useful for wiring up Phase 0 without spend.
    gateway_dry_run: bool = False


settings = Settings()
