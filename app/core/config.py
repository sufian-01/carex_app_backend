from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    env: str = "dev"  # dev | test | prod
    database_url: str = "postgresql+asyncpg://carex:carex@localhost:5432/carex"
    jwt_secret: str = "dev-secret-change-me"
    access_ttl_min: int = 30
    refresh_ttl_days: int = 30

    # OTP
    otp_ttl_sec: int = 300
    otp_max_attempts: int = 5
    otp_resend_gap_sec: int = 30
    otp_daily_limit: int = 10
    dev_fixed_otp: str | None = None  # honoured only when env != prod

    # OTP delivery. console = log only (non-prod). resend = email, msg91 = SMS (India, needs DLT template).
    email_provider: str = "console"
    resend_api_key: str | None = None
    email_from: str = "CareX <noreply@carexhelper.com>"
    sms_provider: str = "console"
    msg91_authkey: str | None = None
    msg91_template_id: str | None = None

    # media: local disk (dev) or S3-compatible (Cloudflare R2 / AWS S3 / MinIO) for prod
    s3_bucket: str | None = None
    s3_endpoint: str | None = None
    s3_access_key: str | None = None
    s3_secret_key: str | None = None
    s3_region: str = "auto"
    allow_local_media: bool = False  # prod only: set true if you mount a persistent disk
    media_dir: str = "./media"
    max_upload_mb: int = 5

    # marketplace economics (all money in paise)
    commission_bps: int = 2000  # 20%
    platform_fee_paise: int = 3000
    cash_lock_paise: int = 10000  # only charged when online_payments is on (needs a real gateway)
    online_payments: bool = False  # keep False until Razorpay is wired; MockGateway must never take real bookings
    cancel_free_window_sec: int = 300

    # dispatch
    offer_ttl_sec: int = 60
    offer_fanout: int = 5
    search_radius_km: float = 10.0

    cors_origins: str = "http://localhost:5170,http://localhost:5173,http://localhost:5174,http://localhost:5175"
    admin_email: str | None = None

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalize_db(cls, v: str) -> str:
        # Render/Railway/Heroku give postgres:// or postgresql://; we need the asyncpg driver and ssl= (not sslmode=)
        if v.startswith("postgres://"):
            v = "postgresql://" + v[len("postgres://"):]
        if v.startswith("postgresql://"):
            v = "postgresql+asyncpg://" + v[len("postgresql://"):]
        return v.replace("sslmode=", "ssl=")

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"

    def validate_for_runtime(self) -> None:
        if self.is_prod:
            if self.jwt_secret == "dev-secret-change-me" or len(self.jwt_secret) < 32:
                raise RuntimeError("JWT_SECRET must be set to a strong value (>=32 chars) in prod")
            if not self.s3_bucket and not self.allow_local_media:
                raise RuntimeError("Set S3_BUCKET (+ keys) for media storage, or ALLOW_LOCAL_MEDIA=true with a persistent disk")
            if self.email_provider == "resend" and not self.resend_api_key:
                raise RuntimeError("RESEND_API_KEY required when EMAIL_PROVIDER=resend")
            if self.sms_provider == "msg91" and not (self.msg91_authkey and self.msg91_template_id):
                raise RuntimeError("MSG91_AUTHKEY and MSG91_TEMPLATE_ID required when SMS_PROVIDER=msg91")
            if self.dev_fixed_otp:
                raise RuntimeError("DEV_FIXED_OTP must not be set in prod")


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
