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


async def send_otp(channel: str, identifier: str, code: str) -> None:
    provider = settings.email_provider if channel == "email" else settings.sms_provider
    if provider == "console":
        if settings.is_prod:
            raise AppError(503, "channel_unavailable", f"Sign in by {channel} is not available right now")
        log.warning("DEV OTP for %s %s: %s", channel, identifier, code)
        return
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            if provider == "resend":
                r = await c.post("https://api.resend.com/emails", headers={"Authorization": f"Bearer {settings.resend_api_key}"}, json={
                    "from": settings.email_from, "to": [identifier], "subject": f"{code} is your CareX code",
                    "text": f"Your CareX verification code is {code}. It expires in {settings.otp_ttl_sec // 60} minutes. Do not share it with anyone."})
            elif provider == "msg91":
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
