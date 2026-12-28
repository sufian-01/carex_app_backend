"""Password hashing with stdlib scrypt (no extra dependency). Format: scrypt$n$r$p$salt$hash (base64)."""
import base64
import hashlib
import hmac
import os

_N, _R, _P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        _, n, r, p, salt, h = stored.split("$")
        calc = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(calc, base64.b64decode(h))
    except (ValueError, TypeError):
        return False


def check_strength(password: str) -> str | None:
    if len(password) < 10:
        return "Use at least 10 characters"
    if password.lower() in {"password123", "1234567890", "qwertyuiop", "carexhelper"}:
        return "That password is too easy to guess"
    if password.isdigit() or password.isalpha():
        return "Mix letters and numbers"
    return None
