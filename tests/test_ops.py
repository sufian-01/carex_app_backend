from app.core.config import Settings


async def test_public_endpoints(client):
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    assert (await client.get("/readyz")).status_code == 200
    ch = (await client.get("/v1/auth/channels")).json()
    assert ch == {"email": True, "phone": True}  # dev/test: console delivery counts as available
    cfg = (await client.get("/v1/catalog/config")).json()
    assert cfg["platform_fee_paise"] == 3000 and cfg["cash_lock_paise"] == 10000
    r = await client.get("/console")
    assert r.status_code == 200 and "CareX Admin" in r.text and r.headers["x-frame-options"] == "DENY"


def test_database_url_is_normalised_for_hosted_postgres():
    assert Settings(database_url="postgres://u:p@h/db").database_url == "postgresql+asyncpg://u:p@h/db"
    assert Settings(database_url="postgresql://u:p@h/db?sslmode=require").database_url == "postgresql+asyncpg://u:p@h/db?ssl=require"
    assert Settings(database_url="sqlite+aiosqlite://").database_url == "sqlite+aiosqlite://"


def test_prod_refuses_unsafe_config():
    import pytest

    base = dict(env="prod", database_url="sqlite+aiosqlite://", dev_fixed_otp=None)
    for kw, msg in [({"jwt_secret": "dev-secret-change-me"}, "JWT_SECRET"),
                    ({"jwt_secret": "x" * 40}, "S3_BUCKET"),
                    ({"jwt_secret": "x" * 40, "s3_bucket": "b", "dev_fixed_otp": "123456"}, "DEV_FIXED_OTP"),
                    ({"jwt_secret": "x" * 40, "s3_bucket": "b", "email_provider": "resend", "resend_api_key": None}, "RESEND_API_KEY")]:
        with pytest.raises(RuntimeError, match=msg):
            Settings(**{**base, **kw}).validate_for_runtime()
    Settings(**base, jwt_secret="x" * 40, s3_bucket="b", email_provider="resend", resend_api_key="k").validate_for_runtime()


async def test_prod_console_provider_refuses_to_send(client, monkeypatch):
    from app.core import config
    monkeypatch.setattr(config.settings, "env", "prod")
    r = await client.post("/v1/auth/otp/request", json={"identifier": "9876543210", "role": "customer"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "channel_unavailable"
