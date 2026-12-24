import uuid

from fastapi import APIRouter, Response
from pydantic import BaseModel
from sqlalchemy import select

from app.core.db import utcnow
from app.core.deps import DB, CurrentUser
from app.core.errors import not_found
from app.models import Notification

router = APIRouter(prefix="/notifications", tags=["notifications"])


class NotificationOut(BaseModel):
    id: str
    kind: str
    title: str
    body: str
    data: dict
    read: bool
    created_at: str


@router.get("", response_model=list[NotificationOut])
async def list_notifications(user: CurrentUser, db: DB, limit: int = 50):
    rows = (await db.scalars(select(Notification).where(Notification.user_id == user.id)
                             .order_by(Notification.created_at.desc()).limit(min(limit, 100)))).all()
    return [NotificationOut(id=str(n.id), kind=n.kind, title=n.title, body=n.body, data=n.data,
                            read=n.read_at is not None, created_at=n.created_at.isoformat()) for n in rows]


@router.post("/{nid}/read", status_code=204)
async def mark_read(nid: uuid.UUID, user: CurrentUser, db: DB) -> Response:
    n = await db.get(Notification, nid)
    if n is None or n.user_id != user.id:
        raise not_found("Notification")
    n.read_at = n.read_at or utcnow()
    return Response(status_code=204)
