import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Notification

log = logging.getLogger("carex.notify")


async def notify(db: AsyncSession, user_id: uuid.UUID, kind: str, title: str, body: str = "", data: dict | None = None) -> None:
    """Persist an in-app notification. Push (FCM/WebPush) and SMS hook in here later."""
    db.add(Notification(user_id=user_id, kind=kind, title=title, body=body, data=data or {}))


def send_otp(channel: str, identifier: str, code: str) -> None:
    """Delivery stub. Replace with SMS (MSG91/Twilio) and email (SES/SendGrid) providers."""
    from app.core.config import settings

    if settings.is_prod:
        log.info("otp queued channel=%s", channel)  # never log the code or full identifier in prod
    else:
        log.warning("DEV OTP for %s %s: %s", channel, identifier, code)
