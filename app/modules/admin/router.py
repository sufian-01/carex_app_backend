import uuid

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.core.db import utcnow
from app.core.deps import DB, Admin
from app.core.errors import conflict, not_found
from app.core.storage import serve
from app.models import Booking, ProviderDocument, ProviderProfile, ReviewEvent, SosTicket, User
from app.modules.notifications.service import notify
from app.modules.providers.router import ProfileOut, build_profile

router = APIRouter(prefix="/admin", tags=["admin"])


class QueueItem(BaseModel):
    provider_id: str
    name: str
    phone: str | None
    email: str | None
    review_status: str
    submitted_at: str | None
    docs: int


class Decision(BaseModel):
    note: str | None = Field(default=None, max_length=1000)
    rejected_document_ids: list[uuid.UUID] = []


class EventOut(BaseModel):
    action: str
    note: str | None
    actor_id: str
    created_at: str


class ProviderDetail(BaseModel):
    provider_id: str
    phone: str | None
    email: str | None
    profile: ProfileOut
    events: list[EventOut]


@router.get("/providers", response_model=list[QueueItem])
async def queue(db: DB, _: Admin, status: str = Query(default="submitted"), limit: int = Query(default=50, le=200), offset: int = 0):
    q = (select(ProviderProfile, func.count(ProviderDocument.id)).outerjoin(
        ProviderDocument, ProviderDocument.provider_id == ProviderProfile.user_id)
        .where(ProviderProfile.review_status == status).group_by(ProviderProfile.user_id)
        .order_by(ProviderProfile.submitted_at).limit(limit).offset(offset))
    rows = (await db.execute(q)).unique().all()
    return [QueueItem(provider_id=str(p.user_id), name=p.user.name, phone=p.user.phone, email=p.user.email,
                      review_status=p.review_status, submitted_at=p.submitted_at.isoformat() if p.submitted_at else None,
                      docs=n) for p, n in rows]


async def _provider(db, pid: uuid.UUID) -> tuple[ProviderProfile, User]:
    p = await db.get(ProviderProfile, pid)
    if p is None:
        raise not_found("Provider")
    return p, p.user


@router.get("/providers/{pid}", response_model=ProviderDetail)
async def provider_detail(pid: uuid.UUID, db: DB, _: Admin):
    p, u = await _provider(db, pid)
    events = (await db.scalars(select(ReviewEvent).where(ReviewEvent.provider_id == pid).order_by(ReviewEvent.created_at))).all()
    return ProviderDetail(provider_id=str(pid), phone=u.phone, email=u.email, profile=await build_profile(db, u),
                          events=[EventOut(action=e.action, note=e.note, actor_id=str(e.actor_id), created_at=e.created_at.isoformat()) for e in events])


def _need_submitted(p: ProviderProfile) -> None:
    if p.review_status != "submitted":
        raise conflict("bad_state", f"Application is '{p.review_status}', not awaiting review")


async def _log(db, pid, admin, action, note):
    db.add(ReviewEvent(provider_id=pid, actor_id=admin.id, action=action, note=note))


@router.post("/providers/{pid}/approve", response_model=ProviderDetail)
async def approve(pid: uuid.UUID, db: DB, admin: Admin):
    p, u = await _provider(db, pid)
    _need_submitted(p)
    docs = (await db.scalars(select(ProviderDocument).where(ProviderDocument.provider_id == pid, ProviderDocument.status == "pending"))).all()
    for d in docs:
        d.status = "accepted"
    p.review_status, p.approved_at, p.review_note = "approved", utcnow(), None
    await _log(db, pid, admin, "approved", None)
    await notify(db, pid, "review.approved", "You're approved", "Go online to start receiving requests.")
    return await provider_detail(pid, db, admin)


@router.post("/providers/{pid}/reject", response_model=ProviderDetail)
async def reject(pid: uuid.UUID, body: Decision, db: DB, admin: Admin):
    p, u = await _provider(db, pid)
    _need_submitted(p)
    if not body.note:
        raise conflict("note_required", "Add a reason so the provider knows what to fix")
    p.review_status, p.review_note = "rejected", body.note
    await _log(db, pid, admin, "rejected", body.note)
    await notify(db, pid, "review.rejected", "Application not approved", body.note)
    return await provider_detail(pid, db, admin)


@router.post("/providers/{pid}/request-info", response_model=ProviderDetail)
async def request_info(pid: uuid.UUID, body: Decision, db: DB, admin: Admin):
    p, u = await _provider(db, pid)
    _need_submitted(p)
    if not body.note:
        raise conflict("note_required", "Say what is missing")
    for did in body.rejected_document_ids:
        d = await db.get(ProviderDocument, did)
        if d and d.provider_id == pid:
            d.status, d.note = "rejected", body.note
    p.review_status, p.review_note = "needs_info", body.note
    await _log(db, pid, admin, "needs_info", body.note)
    await notify(db, pid, "review.needs_info", "More information needed", body.note)
    return await provider_detail(pid, db, admin)


@router.get("/documents/{did}/file")
async def document_file(did: uuid.UUID, db: DB, admin: Admin):
    d = await db.get(ProviderDocument, did)
    if d is None:
        raise not_found("Document")
    await _log(db, d.provider_id, admin, "viewed_document", str(did))  # access audit
    return await serve(d.file_key, d.mime, private=True)


class BookingRow(BaseModel):
    id: str
    status: str
    total_paise: int
    customer_id: str
    provider_id: str | None
    created_at: str


@router.get("/bookings", response_model=list[BookingRow])
async def bookings(db: DB, _: Admin, status: str | None = None, limit: int = Query(default=50, le=200), offset: int = 0):
    q = select(Booking).order_by(Booking.created_at.desc()).limit(limit).offset(offset)
    if status:
        q = q.where(Booking.status == status)
    return [BookingRow(id=str(b.id), status=b.status, total_paise=b.total_paise, customer_id=str(b.customer_id),
                       provider_id=str(b.provider_id) if b.provider_id else None, created_at=b.created_at.isoformat())
            for b in (await db.scalars(q)).all()]


class SosRow(BaseModel):
    id: str
    created_at: str
    status: str
    user_name: str
    user_contact: str | None
    booking_id: str | None
    provider_name: str | None
    provider_phone: str | None
    address: str | None


@router.get("/sos", response_model=list[SosRow])
async def sos_list(db: DB, _: Admin, status: str = "open"):
    rows = (await db.scalars(select(SosTicket).where(SosTicket.status == status).order_by(SosTicket.created_at.desc()).limit(100))).all()
    out = []
    for t in rows:
        u = await db.get(User, t.user_id)
        b = await db.get(Booking, t.booking_id) if t.booking_id else None
        p = await db.get(User, b.provider_id) if b and b.provider_id else None
        out.append(SosRow(id=str(t.id), created_at=t.created_at.isoformat(), status=t.status, user_name=u.name if u else "",
                          user_contact=(u.phone or u.email) if u else None, booking_id=str(t.booking_id) if t.booking_id else None,
                          provider_name=p.name if p else None, provider_phone=p.phone if p else None, address=b.address_line if b else None))
    return out


@router.post("/sos/{sid}/resolve", status_code=204)
async def sos_resolve(sid: uuid.UUID, db: DB, _: Admin) -> Response:
    t = await db.get(SosTicket, sid)
    if t is None:
        raise not_found("SOS ticket")
    t.status = "resolved"
    return Response(status_code=204)
