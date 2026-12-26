"""Environment-backed application configuration and runtime resource guards."""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from flo.kernel.outbox.store import EMAIL_DAILY_CAP, EMAIL_TRANSACTIONAL_RESERVE

CGROUP_V2_MEMORY_LIMIT = Path("/sys/fs/cgroup/memory.max")
ARGON2_PROCESS_BASELINE_MIB = 256
_BYTES_PER_MIB = 1024 * 1024


class Settings(BaseSettings):
    """Base for configuration loaded exclusively from the process environment."""

    model_config = SettingsConfigDict(
        env_prefix="FLO_",
        extra="ignore",
        populate_by_name=True,
    )

    # ponytail: raise only after measuring commit time per row against the request limit.
    import_atomic_max_rows: int = Field(default=10_000, ge=500, le=50_000)

    port: int = Field(default=8080, ge=1, le=65535, validation_alias="PORT")
    fx_feed_url: str = Field(
        default="https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml",
        validation_alias="FX_FEED_URL",
    )

    @field_validator("fx_feed_url")
    @classmethod
    def https_fx_feed(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("FX feed must use HTTPS")
        return value

    database_url: SecretStr | None = Field(default=None, validation_alias="DATABASE_URL")
    migrations_dir: Path = Field(
        default=Path("/app/migrations"),
        validation_alias="MIGRATIONS_DIR",
    )
    storage_endpoint_url: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("S3_ENDPOINT_URL", "STORAGE_ENDPOINT_URL"),
    )
    storage_access_key_id: SecretStr | None = Field(
        default=None,
        validation_alias="S3_ACCESS_KEY_ID",
    )
    storage_secret_access_key: SecretStr | None = Field(
        default=None,
        validation_alias="S3_SECRET_ACCESS_KEY",
    )
    storage_provider: Literal["r2", "local"] = Field(
        default="r2",
        validation_alias="STORAGE_PROVIDER",
    )
    origin_shared_secret: SecretStr | None = Field(
        default=None,
        min_length=32,
        validation_alias="ORIGIN_SHARED_SECRET",
    )
    storage_bucket: Literal["flo-attachments"] = Field(
        default="flo-attachments",
        validation_alias="S3_BUCKET",
    )
    storage_region: str = Field(
        default="auto",
        min_length=1,
        validation_alias="S3_REGION",
    )
    email_provider: Literal["resend", "smtp"] = Field(
        default="smtp",
        validation_alias="EMAIL_PROVIDER",
    )
    email_from: str = Field(
        default="noreply@xlr8flo.local",
        min_length=3,
        validation_alias="EMAIL_FROM",
    )
    email_daily_cap: int = Field(default=EMAIL_DAILY_CAP)
    email_transactional_reserve: int = Field(default=EMAIL_TRANSACTIONAL_RESERVE)

    @model_validator(mode="after")
    def require_reserve_inside_the_cap(self) -> Settings:
        if not 0 <= self.email_transactional_reserve < self.email_daily_cap:
            raise ValueError("email reserve must be at least 0 and below the daily cap")
        return self

    resend_api_key: SecretStr | None = Field(
        default=None,
        validation_alias="RESEND_API_KEY",
    )
    resend_webhook_secret: SecretStr | None = Field(
        default=None,
        validation_alias="RESEND_WEBHOOK_SECRET",
    )
    # a second, full-access key used only by the domain check; the send key stays send-only
    resend_domain_api_key: SecretStr | None = Field(
        default=None,
        validation_alias="RESEND_DOMAIN_API_KEY",
    )
    resend_domain_id: str | None = Field(
        default=None,
        min_length=1,
        validation_alias="RESEND_DOMAIN_ID",
    )
    # Off unless set (E19-S04): attachment hash lookup, docs/ops/attachment-scanning.md.
    malware_hash_api_key: SecretStr | None = Field(
        default=None,
        validation_alias="MALWARE_HASH_API_KEY",
    )
    smtp_host: str = Field(default="localhost", min_length=1, validation_alias="SMTP_HOST")
    smtp_port: int = Field(default=1025, ge=1, le=65535, validation_alias="SMTP_PORT")
    email_timeout_seconds: float = Field(default=10.0, gt=0, le=30)
    gcp_project: str | None = Field(
        default=None,
        min_length=6,
        validation_alias="GCP_PROJECT",
    )
    cloud_run_service: Literal["flo-api"] = Field(
        default="flo-api",
        validation_alias="CLOUD_RUN_SERVICE",
    )
    artifact_registry_location: Literal["us-central1"] = Field(
        default="us-central1",
        validation_alias="ARTIFACT_REGISTRY_LOCATION",
    )
    artifact_registry_repository: Literal["flo"] = Field(
        default="flo",
        validation_alias="ARTIFACT_REGISTRY_REPOSITORY",
    )
    # read-only Neon API key for the compute-hours monitor; empty means "Not measured"
    neon_project_id: str | None = Field(default=None, validation_alias="NEON_PROJECT_ID")
    neon_api_key: SecretStr | None = Field(default=None, validation_alias="NEON_API_KEY")
    quota_timeout_seconds: float = Field(default=5.0, gt=0, le=15)
    # E20-S06 B1: whitespace-separated, not a list (pydantic reads lists as JSON, and a comma would
    # split the deploy's --set-env-vars string). Empty means nobody is an operator.
    operator_emails: str = Field(default="", validation_alias="OPERATOR_EMAILS")
    readiness_timeout_seconds: float = Field(default=1.0, gt=0, le=5)
    readiness_cache_ttl_seconds: float = Field(default=2.0, gt=0, le=5)
    graceful_shutdown_timeout_seconds: int = Field(default=30, ge=1, le=300)
    identity_argon2_time_cost: int = Field(default=3, ge=1, le=10)
    identity_argon2_memory_cost_kib: int = Field(
        default=64 * 1024,
        ge=8 * 1024,
        le=256 * 1024,
    )
    identity_argon2_parallelism: int = Field(default=4, ge=1, le=16)
    identity_argon2_max_concurrency: int = Field(default=4, ge=1, le=32)
    mfa_encryption_key: SecretStr | None = Field(
        default=None,
        validation_alias="MFA_ENCRYPTION_KEY",
    )
    login_identity_max_failures: int = Field(default=10, ge=3, le=100)
    login_client_max_failures: int = Field(default=30, ge=5, le=1000)
    login_window_seconds: int = Field(default=900, ge=60, le=86400)
    login_throttle_jitter_min_ms: int = Field(default=150, ge=0, le=2000)
    login_throttle_jitter_max_ms: int = Field(default=300, ge=0, le=5000)

    @model_validator(mode="after")
    def require_ordered_login_jitter(self) -> Settings:
        if self.login_throttle_jitter_min_ms > self.login_throttle_jitter_max_ms:
            raise ValueError("login throttle minimum jitter must not exceed maximum jitter")
        return self

    mfa_max_failed_attempts: int = Field(default=5, ge=1, le=20)
    mfa_failure_window_seconds: int = Field(default=5 * 60, ge=30, le=3600)
    mfa_lock_duration_seconds: int = Field(default=15 * 60, ge=30, le=86400)
    session_idle_timeout_seconds: int = Field(default=8 * 60 * 60, ge=60)
    session_absolute_timeout_seconds: int = Field(default=12 * 60 * 60, ge=60)
    invitation_ttl_days: int = Field(default=7, ge=1, le=30)
    password_reset_ttl_seconds: int = Field(default=30 * 60, ge=60, le=24 * 60 * 60)
    password_reset_rate_window_seconds: int = Field(
        default=60 * 60,
        ge=60,
        le=24 * 60 * 60,
    )
    password_reset_email_limit: int = Field(default=5, ge=1, le=1000)
    password_reset_ip_limit: int = Field(default=20, ge=1, le=5000)
    # E30-S08. Off by default; `FLO_GOOGLE_SIGN_IN_ENABLED`.
    google_sign_in_enabled: bool = False
    google_client_id: str | None = Field(default=None, validation_alias="GOOGLE_CLIENT_ID")
    google_client_secret: SecretStr | None = Field(
        default=None,
        validation_alias="GOOGLE_CLIENT_SECRET",
    )

    @model_validator(mode="after")
    def require_google_credentials_when_enabled(self) -> Settings:
        secret = self.google_client_secret
        if self.google_sign_in_enabled and not (
            self.google_client_id and secret and secret.get_secret_value()
        ):
            raise ValueError("Google sign-in needs GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET")
        return self

    # E30-S14. Off by default; `FLO_AI_ASSISTANTS_ENABLED`.
    ai_assistants_enabled: bool = False

    signup_enabled: bool = False
    signup_ip_limit: int = Field(default=5, ge=1, le=1000)
    signup_domain_limit: int = Field(default=20, ge=1, le=10000)
    signup_email_limit: int = Field(default=3, ge=1, le=100)
    signup_rate_window_seconds: int = Field(default=60 * 60, ge=60, le=24 * 60 * 60)
    signup_resend_seconds: int = Field(default=60, ge=10, le=60 * 60)
    signup_verify_ip_limit: int = Field(default=30, ge=1, le=1000)
    signup_token_ttl_seconds: int = Field(default=24 * 60 * 60, ge=60 * 60, le=7 * 24 * 60 * 60)
    signup_terms_version: str = "2026-12-draft"
    # E30-S09. Off by default; `FLO_TRIAL_ENABLED`. Every self-serve sign-up then makes a trial.
    trial_enabled: bool = False

    @model_validator(mode="after")
    def require_trial_prerequisites(self) -> Settings:
        if not self.trial_enabled:
            return self
        key = self.mfa_encryption_key
        if not self.signup_enabled:
            raise ValueError("trials need FLO_SIGNUP_ENABLED")
        if self.signup_terms_version.endswith("-draft"):
            raise ValueError("trials need published terms (FLO_SIGNUP_TERMS_VERSION)")
        if key is None or not key.get_secret_value():
            raise ValueError("trials need MFA_ENCRYPTION_KEY")
        return self

    @model_validator(mode="after")
    def require_ordered_session_timeouts(self) -> Settings:
        """Keep the sliding expiry at or before the fixed absolute deadline."""

        if self.session_absolute_timeout_seconds < self.session_idle_timeout_seconds:
            raise ValueError("session absolute timeout must be at least the idle timeout")
        return self

    @field_validator("database_url")
    @classmethod
    def require_neon_transaction_pooler(cls, value: SecretStr | None) -> SecretStr | None:
        """Reject Neon's session endpoint while allowing local PostgreSQL URLs."""

        if value is None:
            return None
        hostname = urlsplit(value.get_secret_value()).hostname
        if hostname is not None and hostname.endswith(".neon.tech"):
            endpoint_name = hostname.partition(".")[0]
            if not endpoint_name.endswith("-pooler"):
                raise ValueError("DATABASE_URL must use the Neon pooled endpoint")
        return value

    @property
    def required_argon2_instance_memory_mib(self) -> int:
        """Return hashing memory plus the process baseline, rounded up to MiB."""

        hashing_kib = self.identity_argon2_memory_cost_kib * self.identity_argon2_max_concurrency
        hashing_mib = (hashing_kib + 1023) // 1024
        return hashing_mib + ARGON2_PROCESS_BASELINE_MIB


def enforce_argon2_memory_limit(
    settings: Settings,
    cgroup_limit_path: Path = CGROUP_V2_MEMORY_LIMIT,
) -> None:
    """Refuse startup when a readable cgroup limit cannot contain configured hashing."""

    try:
        raw_limit = cgroup_limit_path.read_text(encoding="ascii").strip()
    except OSError:
        return
    if raw_limit == "max":
        return

    try:
        limit_bytes = int(raw_limit)
    except ValueError as exc:
        raise RuntimeError(
            f"invalid cgroup memory limit in {cgroup_limit_path}: expected bytes or 'max'"
        ) from exc

    required_mib = settings.required_argon2_instance_memory_mib
    if limit_bytes < required_mib * _BYTES_PER_MIB:
        raise RuntimeError(
            "cgroup memory limit is below the Argon2 safety requirement: "
            f"need at least {required_mib} MiB"
        )
