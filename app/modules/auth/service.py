import hmac
import re
import uuid
from datetime import timedelta

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import auth_event
from app.core.config import settings
from app.core.db import utcnow
from app.core.errors import AppError, bad_request
from app.core.security import create_access_token, create_refresh_token, decode_token, generate_otp, hash_otp
from app.models import OtpCode, RefreshToken, User
from app.modules.auth.schemas import TokenOut, UserOut
from app.modules.notifications.service import send_otp


def normalize_identifier(raw: str) -> tuple[str, str]:
    """Return (channel, canonical identifier). Phone -> '91XXXXXXXXXX', email -> lowercase."""
    raw = raw.strip()
    if "@" in raw:
        try:
            return "email", validate_email(raw, check_deliverability=False).normalized.lower()
        except EmailNotValidError:
            raise bad_request("invalid_identifier", "Enter a valid email address") from None
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if not re.fullmatch(r"[6-9]\d{9}", digits):
        raise bad_request("invalid_identifier", "Enter a valid 10-digit mobile number")
    return "phone", "91" + digits


def user_out(u: User) -> UserOut:
    return UserOut(id=str(u.id), role=u.role, phone=u.phone, email=u.email, name=u.name,
                   photo_url=f"/v1/media/{u.photo_key}" if u.photo_key else None)


async def issue_otp(db: AsyncSession, channel: str, identifier: str, role: str, purpose="login", user_id=None) -> None:
    now = utcnow()
    last = await db.scalar(select(OtpCode).where(OtpCode.identifier == identifier, OtpCode.role == role)
                           .order_by(OtpCode.created_at.desc()).limit(1))
    if last and (now - last.created_at).total_seconds() < settings.otp_resend_gap_sec:
        raise AppError(429, "otp_too_soon", f"Wait {settings.otp_resend_gap_sec} seconds before requesting another code")
    today = await db.scalar(select(func.count()).select_from(OtpCode).where(
        OtpCode.identifier == identifier, OtpCode.created_at > now - timedelta(days=1)))
    if (today or 0) >= settings.otp_daily_limit:
        raise AppError(429, "otp_limit", "Too many codes requested. Try again tomorrow.")
    code = generate_otp()
    db.add(OtpCode(identifier=identifier, channel=channel, role=role, purpose=purpose, user_id=user_id,
                   code_hash=hash_otp(identifier, role, code), expires_at=now + timedelta(seconds=settings.otp_ttl_sec)))
    await send_otp(channel, identifier, code)


async def request_login_otp(db: AsyncSession, raw: str, role: str, ip: str | None = None) -> None:
    channel, ident = normalize_identifier(raw)
    if role == "admin":
        col = User.email if channel == "email" else User.phone
        exists = await db.scalar(select(User.id).where(User.role == "admin", col == ident, User.is_active.is_(True)))
        if not exists:  # do not reveal whether an admin account exists
            return
    await issue_otp(db, channel, ident, role)


async def consume_otp(db: AsyncSession, ident: str, role: str, code: str, purpose: str, ip: str | None = None) -> OtpCode:
    otp = await db.scalar(select(OtpCode).where(
        OtpCode.identifier == ident, OtpCode.role == role, OtpCode.purpose == purpose,
        OtpCode.consumed_at.is_(None)).order_by(OtpCode.created_at.desc()).limit(1))
    if otp is None or otp.expires_at < utcnow():
        raise AppError(400, "otp_invalid", "Code expired or not found. Request a new one.")
    if otp.attempts >= settings.otp_max_attempts:
        auth_event(db, role, ident, "otp_locked", ip)
        await db.commit()
        raise AppError(429, "otp_locked", "Too many wrong attempts. Request a new code.")
    otp.attempts += 1
    if not hmac.compare_digest(otp.code_hash, hash_otp(ident, role, code)):
        auth_event(db, role, ident, "otp_failed", ip)
        await db.commit()  # persist the attempt counter even though we raise
        raise AppError(400, "otp_invalid", "That code is not right")
    otp.consumed_at = utcnow()
    return otp


async def verify_login(db: AsyncSession, raw: str, role: str, code: str, name: str | None, ip: str | None = None) -> TokenOut:
    channel, ident = normalize_identifier(raw)
    await consume_otp(db, ident, role, code, "login", ip)
    col = User.email if channel == "email" else User.phone
    user = await db.scalar(select(User).where(User.role == role, col == ident))
    is_new = False
    if user is None:
        if role == "admin":
            raise AppError(403, "forbidden", "Not an admin account")
        user = User(role=role, name=(name or "").strip(), **{channel: ident})
        db.add(user)
        await db.flush()
        is_new = True
        if role == "provider":
            from app.models import ProviderProfile
            db.add(ProviderProfile(user_id=user.id))
    elif not user.is_active:
        auth_event(db, role, ident, "blocked_suspended", ip, user.id)
        await db.commit()
        raise AppError(403, "account_disabled", "This account is suspended. Contact CareX support.")
    elif name and not user.name:
        user.name = name.strip()
    auth_event(db, role, ident, "signup" if is_new else "login", ip, user.id)
    return await issue_tokens(db, user, is_new)


async def issue_tokens(db: AsyncSession, user: User, is_new: bool = False) -> TokenOut:
    jti = uuid.uuid4()
    refresh, exp = create_refresh_token(user.id, jti)
    db.add(RefreshToken(id=jti, user_id=user.id, expires_at=exp))
    return TokenOut(access_token=create_access_token(user.id, user.role), refresh_token=refresh,
                    user=user_out(user), is_new=is_new)


async def refresh(db: AsyncSession, token: str) -> TokenOut:
    data = decode_token(token, "refresh")
    jti = uuid.UUID(data["jti"])
    # atomic rotate: only one request can flip revoked False->True
    res = await db.execute(update(RefreshToken).where(RefreshToken.id == jti, RefreshToken.revoked.is_(False))
                           .values(revoked=True))
    if res.rowcount != 1:
        raise AppError(401, "invalid_token", "Session no longer valid")
    user = await db.get(User, uuid.UUID(data["sub"]))
    if user is None or not user.is_active:
        raise AppError(401, "invalid_token", "Account not found or disabled")
    return await issue_tokens(db, user)


async def logout(db: AsyncSession, token: str) -> None:
    try:
        jti = uuid.UUID(decode_token(token, "refresh")["jti"])
    except AppError:
        return
    await db.execute(update(RefreshToken).where(RefreshToken.id == jti).values(revoked=True))


_DUMMY_HASH = None


async def password_login(db: AsyncSession, email: str, password: str, ip: str | None = None) -> TokenOut:
    """Staff sign-in with email + password. Five wrong tries lock the account for 15 minutes."""
    from app.core.passwords import hash_password, verify_password

    global _DUMMY_HASH
    channel, ident = normalize_identifier(email)
    bad = AppError(401, "bad_credentials", "Wrong email or password")
    user = await db.scalar(select(User).where(User.role == "admin", User.email == ident)) if channel == "email" else None
    now = utcnow()
    if user is None or not user.is_active or not user.password_hash:
        _DUMMY_HASH = _DUMMY_HASH or hash_password("not-a-real-password")  # keep timing similar for unknown accounts
        verify_password(password, _DUMMY_HASH)
        auth_event(db, "admin", ident, "password_failed", ip, user.id if user else None)
        await db.commit()
        raise bad
    if user.locked_until and user.locked_until > now:
        raise AppError(429, "locked", "Too many wrong attempts. Try again in 15 minutes or sign in with an emailed code.")
    if not verify_password(password, user.password_hash):
        user.failed_logins += 1
        if user.failed_logins >= 5:
            user.failed_logins, user.locked_until = 0, now + timedelta(minutes=15)
            auth_event(db, "admin", ident, "password_locked", ip, user.id)
        else:
            auth_event(db, "admin", ident, "password_failed", ip, user.id)
        await db.commit()
        raise bad
    user.failed_logins, user.locked_until = 0, None
    auth_event(db, "admin", ident, "password_login", ip, user.id)
    return await issue_tokens(db, user)


async def admin_start(db: AsyncSession, raw: str, forgot: bool, ip: str | None = None) -> str:
    """First step of staff sign-in. Returns which screen to show: 'password' (has one) or 'code' (first time, or forgot).

    Unknown or removed emails also get 'code' and no mail is sent, so the screen does not reveal who is on the team.
    """
    channel, ident = normalize_identifier(raw)
    if channel != "email":
        raise bad_request("email_required", "Enter your work email address")
    user = await db.scalar(select(User).where(User.role == "admin", User.email == ident, User.is_active.is_(True)))
    if user is not None and user.password_hash and not forgot:
        return "password"
    await request_login_otp(db, ident, "admin", ip)
    return "code"


async def admin_set_password(db: AsyncSession, raw: str, code: str, password: str, ip: str | None = None) -> TokenOut:
    """Emailed code + new password in one step. Used for the first sign-in and for 'forgot password'."""
    from app.core.audit import audit
    from app.core.passwords import check_strength, hash_password

    channel, ident = normalize_identifier(raw)
    weak = check_strength(password)
    if weak:  # checked before the code is consumed, so a weak password does not burn the code
        raise bad_request("weak_password", weak)
    await consume_otp(db, ident, "admin", code, "login", ip)
    user = await db.scalar(select(User).where(User.role == "admin", User.email == ident, User.is_active.is_(True))) if channel == "email" else None
    if user is None:
        raise AppError(403, "forbidden", "Not an active team account")
    had = bool(user.password_hash)
    user.password_hash, user.failed_logins, user.locked_until = hash_password(password), 0, None
    await db.execute(update(RefreshToken).where(RefreshToken.user_id == user.id).values(revoked=True))  # other sessions end
    audit(db, user, "admin.password_reset" if had else "admin.password_create", "user", user.id)
    auth_event(db, "admin", ident, "password_reset" if had else "password_create", ip, user.id)
    return await issue_tokens(db, user)
