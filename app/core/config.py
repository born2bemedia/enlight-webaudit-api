from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Website Audit Backend"
    app_env: str = "development"
    log_level: str = "INFO"
    api_v1_prefix: str = "/api/v1"
    frontend_origin: str = "http://localhost:3000"
    base_url: str | None = None
    railway_public_domain: str | None = None

    database_url: str = "sqlite+aiosqlite:///./webaudit.db"
    redis_url: str = "redis://localhost:6379/0"

    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-sonnet-4-6"
    google_safe_browsing_api_key: str | None = None
    virustotal_api_key: str | None = None

    site_report_cache_ttl_seconds: int = 86400
    trust_check_cache_ttl_seconds: int = 86400
    site_report_rate_limit: str = "5/minute"
    trust_check_rate_limit: str = "30/minute"
    site_report_navigation_timeout_ms: int = 25000
    site_report_pending_timeout_seconds: int = 600
    celery_task_always_eager: bool = False

    storage_dir: str = "storage"
    reports_subdir: str = "reports"
    artifact_storage_backend: str = "local"
    artifact_bucket_name: str | None = Field(default=None, validation_alias=AliasChoices("ARTIFACT_BUCKET_NAME", "BUCKET"))
    artifact_bucket_endpoint: str | None = Field(default=None, validation_alias=AliasChoices("ARTIFACT_BUCKET_ENDPOINT", "ENDPOINT"))
    artifact_bucket_region: str | None = Field(default=None, validation_alias=AliasChoices("ARTIFACT_BUCKET_REGION", "REGION"))
    artifact_access_key_id: str | None = Field(default=None, validation_alias=AliasChoices("ARTIFACT_ACCESS_KEY_ID", "ACCESS_KEY_ID"))
    artifact_secret_access_key: str | None = Field(
        default=None, validation_alias=AliasChoices("ARTIFACT_SECRET_ACCESS_KEY", "SECRET_ACCESS_KEY")
    )
    artifact_bucket_addressing_style: str = "virtual"

    request_timeout_seconds: float = 12.0
    anthropic_request_timeout_seconds: float = 90.0
    user_agent: str = Field(default="webaudit-backend/0.1")

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.frontend_origin.split(",") if origin.strip()]

    @property
    def resolved_base_url(self) -> str:
        if self.base_url and self.base_url.strip():
            return self.base_url.rstrip("/")
        if self.railway_public_domain and self.railway_public_domain.strip():
            return f"https://{self.railway_public_domain.strip()}"
        return "http://localhost:8000"

    @property
    def reports_dir(self) -> str:
        return str(Path(self.storage_dir) / self.reports_subdir)

    @property
    def artifact_storage_is_s3(self) -> bool:
        return self.artifact_storage_backend.strip().lower() == "s3"

    @property
    def sqlalchemy_database_url(self) -> str:
        url = self.database_url.strip()
        if url.startswith("postgresql+asyncpg://"):
            return url
        if url.startswith("postgres://"):
            return "postgresql+asyncpg://" + url[len("postgres://") :]
        if url.startswith("postgresql://"):
            return "postgresql+asyncpg://" + url[len("postgresql://") :]
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()
