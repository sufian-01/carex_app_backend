import logging
import uuid

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import AppError
from app.models import Notification

log = logging.getLogger("carex.notify")


async def notify(db: AsyncSession, user_id: uuid.UUID, kind: str, title: str, body: str = "", data: dict | None = None) -> None:
    """Persist an in-app notification. Web Push / FCM hook in here later."""
    db.add(Notification(user_id=user_id, kind=kind, title=title, body=body, data=data or {}))


def channels() -> dict[str, bool]:
    """Which OTP channels can actually deliver. Apps hide unavailable ones."""
    dev = not settings.is_prod
    return {"email": settings.email_provider != "console" or dev, "phone": settings.sms_provider != "console" or dev}


async def send_email(to: str, subject: str, text: str) -> None:
    """Transactional email through Resend. Raises AppError(503) when delivery fails."""
    if settings.email_provider != "resend":
        if settings.is_prod:
            raise AppError(503, "channel_unavailable", "Email is not available right now")
        log.warning("DEV EMAIL to %s: %s | %s", to, subject, text)
        return
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post("https://api.resend.com/emails", headers={"Authorization": f"Bearer {settings.resend_api_key}"},
                             json={"from": settings.email_from, "to": [to], "subject": subject, "text": text})
        if r.status_code >= 300:
            log.error("email provider failed: %s", r.status_code)
            raise AppError(503, "otp_send_failed", "Could not send the message. Try again in a moment.")
    except httpx.HTTPError:
        log.exception("email provider unreachable")
        raise AppError(503, "otp_send_failed", "Could not send the message. Try again in a moment.") from None


async def alert_admin(subject: str, text: str) -> None:
    """Best-effort page to the operator (ADMIN_EMAIL). Never blocks or fails the caller."""
    if not settings.admin_email:
        log.error("ADMIN ALERT (no ADMIN_EMAIL set): %s", subject)
        return
    try:
        await send_email(settings.admin_email, subject, text)
    except Exception:  # noqa: BLE001
        log.exception("could not deliver admin alert: %s", subject)


async def send_otp(channel: str, identifier: str, code: str) -> None:
    if channel == "email":
        if settings.email_provider == "console":
            if settings.is_prod:
                raise AppError(503, "channel_unavailable", "Sign in by email is not available right now")
            log.warning("DEV OTP for email %s: %s", identifier, code)
            return
        return await send_email(identifier, f"{code} is your CareX code",
                                f"Your CareX verification code is {code}. It expires in {settings.otp_ttl_sec // 60} minutes. Do not share it with anyone.")
    provider = settings.sms_provider
    if provider == "console":
        if settings.is_prod:
            raise AppError(503, "channel_unavailable", "Sign in by phone is not available right now")
        log.warning("DEV OTP for phone %s: %s", identifier, code)
        return
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            if provider == "msg91":
                r = await c.post("https://control.msg91.com/api/v5/otp", params={
                    "template_id": settings.msg91_template_id, "mobile": identifier, "authkey": settings.msg91_authkey, "otp": code})
            else:
                raise AppError(500, "bad_config", f"Unknown OTP provider '{provider}'")
        if r.status_code >= 300:
            log.error("otp provider %s failed: %s", provider, r.status_code)  # never log the code or the identifier
            raise AppError(503, "otp_send_failed", "Could not send the code. Try again in a moment.")
    except httpx.HTTPError:
        log.exception("otp provider %s unreachable", provider)
        raise AppError(503, "otp_send_failed", "Could not send the code. Try again in a moment.") from None
