import json
import os
from functools import lru_cache
from typing import List, Optional, Union

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    model_config = {"env_file": ".env", "extra": "ignore", "case_sensitive": False}

    # App & server
    app_name: str = "Alder & Sage"
    app_env: str = "development"
    debug: bool = False
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "info"
    app_base_url: str = ""
    frontend_url: Optional[str] = None
    cors_origins: Union[List[str], str] = [
        "http://localhost:3000",
        "http://localhost:3001",
        "http://localhost:5173",
        "http://localhost:5174",
        "http://localhost:8080",
    ]

    # Database & Redis
    database_url: str = "sqlite+aiosqlite:///./alder_sage.db"
    async_database_url: str = "sqlite+aiosqlite:///./alder_sage.db"
    database_ssl_root_cert: str = ""
    db_pool_recycle_seconds: int | None = Field(default=None, gt=0)
    db_warm_connections: int = Field(default=10, ge=0, le=10)
    redis_url: str = "redis://localhost:6379/0"

    # Security & JWT
    jwt_secret_key: str = "change-me-in-production"
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 60
    phi_encryption_key: str = ""
    phi_previous_keys: str = ""
    master_admin_email: str = ""
    doctor_email: str = "doctor@clinic.com"
    doctor_password_hash: str = ""

    # Rate limits (per 60s window)
    rate_limit_auth: int = 5
    rate_limit_catalogue: int = 120
    rate_limit_public: int = 30
    rate_limit_general: int = 100

    # Clinic / Cron defaults
    clinic_name: str = "Alder & Sage"
    clinic_timezone: str = "Asia/Kolkata"
    warning_hours_before: int = 48
    reminder_hours_before: int = 24
    compliance_threshold_pct: int = 70
    daily_cron_time: str = "08:00"
    dry_run_mode: bool = False

    # Integrations: Google, Calendly, AI, Alerts
    google_client_id: str = ""
    google_client_secret: str = ""
    google_sheets_service_account_file: str = ""
    google_service_account_json: str = ""
    google_sheets_api_key: Optional[str] = None
    google_calendar_id: str = "primary"
    google_calendar_public_url: str = ""
    google_sheets_lock_file: str = "/tmp/patient_intake_sheets.lock"

    calendly_client_id: str = ""
    calendly_client_secret: str = ""
    calendly_webhook_signing_key: str = ""
    calendly_organization_url: str = ""

    gmail_client_id: str = ""
    gmail_client_secret: str = ""
    gmail_refresh_token: str = ""
    gmail_topic_name: str = ""
    gmail_push_service_account_email: str = ""
    gmail_push_audience: str = ""
    gmail_refresh_token_issued_at: str = ""
    gmail_oauth_refresh_ttl_days: int = 7
    alert_recipient_email: str = ""

    # Credentials alone must never authorize an intake destination.
    approved_intake_endpoint: str = ""
    approved_intake_provider: str = ""
    approved_intake_model: str = ""
    approved_schedule_sheet: bool = False
    openrouter_base_url: str = ""
    openrouter_api_key: str = ""
    openrouter_model: str = ""
    groq_base_url: str = ""
    groq_api_key: str = ""
    groq_model: str = ""
    cerebras_base_url: str = ""
    cerebras_api_key: str = ""
    cerebras_model: str = ""
    nim_base_url: str = ""
    nim_api_key: str = ""
    nim_model: str = ""
    gemini_api_key: Optional[str] = None
    gemini_model: str = "gemini-1.5-flash"

    discord_webhook_url: Optional[str] = None
    slack_webhook_url: Optional[str] = None
    moderation_api_key: Optional[str] = None
    moderation_api_url: Optional[str] = None
    sendgrid_api_key: Optional[str] = None

    @field_validator("clinic_timezone", mode="before")
    @classmethod
    def normalize_clinic_timezone(cls, v):
        if isinstance(v, str):
            val = v.strip()
            if val.upper() in ("UTC+05:30", "UTC+5:30", "+05:30", "IST"):
                return "Asia/Kolkata"
            return val or "Asia/Kolkata"
        return v

    @field_validator("cors_origins", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v):
        if isinstance(v, str):
            if v.startswith("[") and v.endswith("]"):
                try:
                    return json.loads(v)
                except Exception:
                    pass
            return [i.strip() for i in v.split(",") if i.strip()]
        return v

    # Compatibility aliases for legacy config.settings callers
    @property
    def secret_key(self) -> str:
        return self.jwt_secret_key

    @property
    def algorithm(self) -> str:
        return self.jwt_algorithm

    @property
    def access_token_expire_minutes(self) -> int:
        return self.jwt_access_token_expire_minutes

    @property
    def get_async_db_url(self) -> str:
        url = os.getenv("DATABASE_URL") or self.database_url
        if url.startswith("postgres://"):
            url = url.replace("postgres://", "postgresql://", 1)
        if "postgresql://" in url and "asyncpg" not in url:
            url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
        if url.startswith("sqlite://") and "+aiosqlite" not in url:
            url = url.replace("sqlite://", "sqlite+aiosqlite://", 1)
        return url

    @property
    def sync_database_url(self) -> str:
        return self.get_async_db_url.replace("+asyncpg", "").replace("+aiosqlite", "")

    def validate_production_secrets(self) -> None:
        if self.app_env.lower() == "production" and (
            not self.jwt_secret_key or self.jwt_secret_key == "change-me-in-production"
        ):
            raise RuntimeError("JWT_SECRET_KEY must be set to a strong secret in production")


@lru_cache()
def get_settings() -> Settings:
    return Settings(_env_file=None) if os.getenv("OUTPATIENT_OFFLINE") == "1" else Settings()


settings = get_settings()
