import hashlib
import hmac
import secrets
import uuid
from datetime import timedelta

import jwt

from app.core.config import settings
from app.core.db import utcnow
from app.core.errors import AppError

ALGO = "HS256"


def _encode(payload: dict) -> str:
    return jwt.encode(payload, settings.jwt_secret, algorithm=ALGO)


def create_access_token(user_id: uuid.UUID, role: str) -> str:
    now = utcnow()
    return _encode({"sub": str(user_id), "role": role, "typ": "access", "iat": now,
                    "exp": now + timedelta(minutes=settings.access_ttl_min)})


def create_refresh_token(user_id: uuid.UUID, jti: uuid.UUID) -> tuple[str, object]:
    now = utcnow()
    exp = now + timedelta(days=settings.refresh_ttl_days)
    return _encode({"sub": str(user_id), "jti": str(jti), "typ": "refresh", "iat": now, "exp": exp}), exp


def decode_token(token: str, typ: str) -> dict:
    try:
        data = jwt.decode(token, settings.jwt_secret, algorithms=[ALGO])
    except jwt.ExpiredSignatureError:
        raise AppError(401, "token_expired", "Session expired") from None
    except jwt.PyJWTError:
        raise AppError(401, "invalid_token", "Invalid token") from None
    if data.get("typ") != typ:
        raise AppError(401, "invalid_token", "Invalid token type")
    return data


def hash_otp(identifier: str, role: str, code: str) -> str:
    msg = f"{identifier}|{role}|{code}".encode()
    return hmac.new(settings.jwt_secret.encode(), msg, hashlib.sha256).hexdigest()


def generate_otp() -> str:
    if settings.dev_fixed_otp and not settings.is_prod:
        return settings.dev_fixed_otp
    return f"{secrets.randbelow(900000) + 100000}"


def gen_start_code() -> str:
    return f"{secrets.randbelow(9000) + 1000}"
