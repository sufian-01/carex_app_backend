from functools import lru_cache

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

    # media
    media_dir: str = "./media"
    max_upload_mb: int = 5

    # marketplace economics (all money in paise)
    commission_bps: int = 2000  # 20%
    platform_fee_paise: int = 3000
    cash_lock_paise: int = 10000
    cancel_free_window_sec: int = 300

    # dispatch
    offer_ttl_sec: int = 60
    offer_fanout: int = 5
    search_radius_km: float = 10.0

    cors_origins: str = "http://localhost:5170,http://localhost:5173,http://localhost:5174"
    admin_email: str | None = None

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"

    def validate_for_runtime(self) -> None:
        if self.is_prod:
            if self.jwt_secret == "dev-secret-change-me" or len(self.jwt_secret) < 32:
                raise RuntimeError("JWT_SECRET must be set to a strong value (>=32 chars) in prod")
            if self.dev_fixed_otp:
                raise RuntimeError("DEV_FIXED_OTP must not be set in prod")


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
