import uuid
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.core.db import utcnow
from app.core.deps import DB, CurrentUser
from app.core.errors import AppError, not_found
from app.models import Booking, Issue
from app.modules.notifications.service import alert_admin

router = APIRouter(prefix="/support", tags=["support"])

Category = Literal["safety", "misconduct", "payment", "no_show", "quality", "fraud", "other"]


class IssueIn(BaseModel):
    category: Category
    description: str = Field(min_length=10, max_length=2000)
    booking_id: uuid.UUID | None = None


class IssueOut(BaseModel):
    id: str
    category: str
    description: str
    status: str
    resolution: str | None
    booking_id: str | None
    created_at: str


def _out(i: Issue) -> IssueOut:
    return IssueOut(id=str(i.id), category=i.category, description=i.description, status=i.status, resolution=i.resolution,
                    booking_id=str(i.booking_id) if i.booking_id else None, created_at=i.created_at.isoformat())


@router.post("/issues", response_model=IssueOut, status_code=201)
async def report(body: IssueIn, user: CurrentUser, db: DB):
    """A customer or provider reports a problem, a safety concern or a policy violation."""
    if user.role == "admin":
        raise AppError(403, "forbidden", "Admins cannot file reports")
    today = await db.scalar(select(func.count()).select_from(Issue).where(Issue.reporter_id == user.id, Issue.created_at > utcnow() - timedelta(days=1)))
    if (today or 0) >= 10:
        raise AppError(429, "too_many_reports", "You have sent many reports today. Our team will get back to you.")
    against = None
    if body.booking_id:
        b = await db.get(Booking, body.booking_id)
        if b is None or user.id not in (b.customer_id, b.provider_id):
            raise not_found("Booking")
        against = b.provider_id if user.id == b.customer_id else b.customer_id
    i = Issue(reporter_id=user.id, against_id=against, booking_id=body.booking_id, category=body.category, description=body.description.strip())
    db.add(i)
    await db.flush()
    if body.category in ("safety", "fraud"):
        await alert_admin(f"{body.category.upper()} report from a {user.role}", f"{user.name} filed a {body.category} report. Open the admin panel, Issues.")
    return _out(i)


@router.get("/issues", response_model=list[IssueOut])
async def my_reports(user: CurrentUser, db: DB):
    rows = (await db.scalars(select(Issue).where(Issue.reporter_id == user.id).order_by(Issue.created_at.desc()).limit(30))).all()
    return [_out(i) for i in rows]
