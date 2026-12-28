import uuid
from typing import Literal

from fastapi import APIRouter, Query, Response
from sqlalchemy import select

from app.core.db import utcnow
from app.core.deps import DB, Customer, Provider
from app.core.errors import bad_request, not_found
from app.models import (
    Address,
    Booking,
    BookingOffer,
    ProviderProfile,
    ProviderService,
    Review,
    Service,
    SosTicket,
    User,
    WalletEntry,
)
from app.modules.bookings import service as svc
from app.modules.bookings.schemas import (
    BookingCreate,
    BookingOut,
    CancelIn,
    EarningsOut,
    OfferOut,
    PartyOut,
    PayIn,
    ProviderCard,
    ProviderDetail,
    ReviewIn,
    ReviewOut,
    StartIn,
)
from app.modules.notifications.service import alert_admin

customer = APIRouter(prefix="/customer", tags=["customer"])
provider = APIRouter(prefix="/provider", tags=["provider"])


def _photo(u: User) -> str | None:
    return f"/v1/media/{u.photo_key}" if u.photo_key else None


async def _view(db, b: Booking, viewer: User) -> BookingOut:
    is_customer = viewer.id == b.customer_id
    prov = cust = None
    if b.provider_id:
        p = await db.get(User, b.provider_id)
        pp = await db.get(ProviderProfile, b.provider_id)
        prov = PartyOut(id=str(p.id), name=p.name, photo_url=_photo(p), rating=round(pp.rating_avg, 2) if pp else None,
                        phone=p.phone if b.status in ("confirmed", "in_progress", "completed") else None)
    if not is_customer and b.provider_id == viewer.id:
        c = await db.get(User, b.customer_id)
        cust = PartyOut(id=str(c.id), name=c.name, photo_url=_photo(c),
                        phone=c.phone if b.status in ("confirmed", "in_progress", "completed") else None)
    reviewed = await db.scalar(select(Review.id).where(Review.booking_id == b.id)) if b.status == "completed" else True
    return BookingOut(
        id=str(b.id), status=b.status, service_slug=b.service.slug, service_name=b.service.name, hours=b.hours,
        scheduled_at=b.scheduled_at, address_line=b.address_line, lat=b.lat, lng=b.lng, price_paise=b.price_paise,
        fee_paise=b.fee_paise, total_paise=b.total_paise, pay_mode=b.pay_mode,
        cash_lock_paise=svc.lock_amount(b), note=b.note,
        start_code=b.start_code if is_customer and b.status in ("confirmed", "in_progress") else None,
        provider=prov, customer=cust, can_review=is_customer and b.status == "completed" and not reviewed,
        created_at=b.created_at)


async def _own(db, bid: uuid.UUID, user: User, *, as_customer: bool) -> Booking:
    await svc.sweep(db, booking_id=bid)
    b = await db.get(Booking, bid, populate_existing=True)
    owner = b and ((b.customer_id == user.id) if as_customer else (b.provider_id == user.id))
    if not owner:
        raise not_found("Booking")
    return b


# ---------------- customer: discovery ----------------
@customer.get("/providers", response_model=list[ProviderCard])
async def providers(db: DB, _: Customer, service: str, lat: float = Query(ge=-90, le=90), lng: float = Query(ge=-180, le=180),
                    sort: Literal["nearest", "rating", "price"] = "nearest"):
    s = await db.scalar(select(Service).where(Service.slug == service, Service.active.is_(True)))
    if s is None:
        raise not_found("Service")
    cands = await svc.find_candidates(db, s, lat, lng, online_only=True, exclude_busy=False)
    cards = [ProviderCard(id=str(p.user_id), name=p.user.name, photo_url=_photo(p.user), rating=round(p.rating_avg, 2),
                          rating_count=p.rating_count, years_exp=p.years_exp, jobs_done=p.jobs_done, languages=p.languages,
                          bio=p.bio, distance_km=round(d, 1), rate_paise=r) for p, r, d in cands]
    key = {"nearest": lambda c: c.distance_km, "rating": lambda c: -c.rating, "price": lambda c: c.rate_paise}[sort]
    return sorted(cards, key=key)


@customer.get("/providers/{pid}", response_model=ProviderDetail)
async def provider_detail(pid: uuid.UUID, db: DB, _: Customer, service: str, lat: float = Query(ge=-90, le=90), lng: float = Query(ge=-180, le=180)):
    s = await db.scalar(select(Service).where(Service.slug == service))
    if s is None:
        raise not_found("Service")
    cands = await svc.find_candidates(db, s, lat, lng, online_only=False, only=pid, exclude_busy=False)
    if not cands:
        raise not_found("Provider")
    p, rate, d = cands[0]
    revs = (await db.scalars(select(Review).where(Review.provider_id == pid).order_by(Review.created_at.desc()).limit(3))).all()
    return ProviderDetail(id=str(pid), name=p.user.name, photo_url=_photo(p.user), rating=round(p.rating_avg, 2),
                          rating_count=p.rating_count, years_exp=p.years_exp, jobs_done=p.jobs_done, languages=p.languages,
                          bio=p.bio, distance_km=round(d, 1), rate_paise=rate,
                          reviews=[ReviewOut(rating=r.rating, text=r.text, created_at=r.created_at) for r in revs])


# ---------------- customer: bookings ----------------
@customer.post("/bookings", response_model=BookingOut, status_code=201)
async def create_booking(body: BookingCreate, db: DB, user: Customer):
    line, lat, lng = body.address_line, body.lat, body.lng
    if body.address_id:
        a = await db.get(Address, body.address_id)
        if a is None or a.user_id != user.id:
            raise not_found("Address")
        line, lat, lng = a.line1, a.lat, a.lng
    if line is None or lat is None or lng is None:
        raise bad_request("address_required", "Provide address_id, or address_line with lat and lng")
    b = await svc.create_booking(db, user, service_slug=body.service_slug, address_line=line, lat=lat, lng=lng, hours=body.hours,
                                 scheduled_at=body.scheduled_at, note=body.note, provider_id=body.provider_id)
    return await _view(db, b, user)


@customer.get("/bookings", response_model=list[BookingOut])
async def my_bookings(db: DB, user: Customer, limit: int = Query(default=30, le=100), offset: int = 0):
    await svc.sweep(db)
    rows = (await db.scalars(select(Booking).where(Booking.customer_id == user.id)
                             .order_by(Booking.created_at.desc()).limit(limit).offset(offset))).all()
    return [await _view(db, b, user) for b in rows]


@customer.get("/bookings/{bid}", response_model=BookingOut)
async def booking(bid: uuid.UUID, db: DB, user: Customer):
    return await _view(db, await _own(db, bid, user, as_customer=True), user)


@customer.post("/bookings/{bid}/pay", response_model=BookingOut)
async def pay(bid: uuid.UUID, body: PayIn, db: DB, user: Customer):
    b = await _own(db, bid, user, as_customer=True)
    return await _view(db, await svc.pay(db, user, b, body.mode), user)


@customer.post("/bookings/{bid}/cancel", response_model=BookingOut)
async def customer_cancel(bid: uuid.UUID, body: CancelIn, db: DB, user: Customer):
    b = await _own(db, bid, user, as_customer=True)
    return await _view(db, await svc.cancel(db, user, b, body.reason), user)


@customer.post("/bookings/{bid}/review", status_code=201)
async def review(bid: uuid.UUID, body: ReviewIn, db: DB, user: Customer) -> Response:
    b = await _own(db, bid, user, as_customer=True)
    await svc.add_review(db, user, b, body.rating, body.text)
    return Response(status_code=201)


@customer.post("/bookings/{bid}/sos", status_code=201)
async def sos(bid: uuid.UUID, db: DB, user: Customer) -> Response:
    b = await _own(db, bid, user, as_customer=True)
    db.add(SosTicket(user_id=user.id, booking_id=b.id))
    await alert_admin(f"SOS from {user.name or 'a customer'}", f"SOS pressed by {user.name} (+{user.phone or user.email}) on booking {b.id}. Open /console now.")
    return Response(status_code=201)


# ---------------- provider ----------------
@provider.get("/offers", response_model=list[OfferOut])
async def offers(db: DB, user: Provider):
    await svc.sweep(db)
    now = utcnow()
    rows = (await db.scalars(select(BookingOffer).where(BookingOffer.provider_id == user.id, BookingOffer.status == "pending")
                             .order_by(BookingOffer.created_at))).all()
    out = []
    for o in rows:
        b = o.booking
        out.append(OfferOut(id=str(o.id), booking_id=str(b.id), service_name=b.service.name, hours=b.hours,
                            distance_km=o.distance_km, area=b.address_line.split(",")[-1].strip(),  # exact address only after accept
                            scheduled_at=b.scheduled_at, earn_paise=b.price_paise - b.commission_paise, note=b.note,
                            seconds_left=max(int((o.expires_at - now).total_seconds()), 0)))
    return out


@provider.post("/offers/{oid}/accept", response_model=BookingOut)
async def accept(oid: uuid.UUID, db: DB, user: Provider):
    b = await svc.accept_offer(db, user, oid)
    return await _view(db, b, user)


@provider.post("/offers/{oid}/reject", status_code=204)
async def reject(oid: uuid.UUID, db: DB, user: Provider) -> Response:
    await svc.reject_offer(db, user, oid)
    return Response(status_code=204)


@provider.get("/bookings", response_model=list[BookingOut])
async def provider_bookings(db: DB, user: Provider, status: str | None = None, limit: int = Query(default=30, le=100), offset: int = 0):
    q = select(Booking).where(Booking.provider_id == user.id).order_by(Booking.created_at.desc()).limit(limit).offset(offset)
    if status:
        q = q.where(Booking.status == status)
    return [await _view(db, b, user) for b in (await db.scalars(q)).all()]


@provider.get("/bookings/{bid}", response_model=BookingOut)
async def provider_booking(bid: uuid.UUID, db: DB, user: Provider):
    return await _view(db, await _own(db, bid, user, as_customer=False), user)


@provider.post("/bookings/{bid}/start", response_model=BookingOut)
async def start(bid: uuid.UUID, body: StartIn, db: DB, user: Provider):
    b = await _own(db, bid, user, as_customer=False)
    return await _view(db, await svc.start(db, user, b, body.code), user)


@provider.post("/bookings/{bid}/complete", response_model=BookingOut)
async def complete(bid: uuid.UUID, db: DB, user: Provider):
    b = await _own(db, bid, user, as_customer=False)
    return await _view(db, await svc.complete(db, user, b), user)


@provider.post("/bookings/{bid}/cancel", response_model=BookingOut)
async def provider_cancel(bid: uuid.UUID, body: CancelIn, db: DB, user: Provider):
    b = await _own(db, bid, user, as_customer=False)
    return await _view(db, await svc.cancel(db, user, b, body.reason), user)


@provider.get("/earnings", response_model=EarningsOut)
async def earnings(db: DB, user: Provider, limit: int = Query(default=50, le=200)):
    p = await db.get(ProviderProfile, user.id)
    rows = (await db.scalars(select(WalletEntry).where(WalletEntry.provider_id == user.id)
                             .order_by(WalletEntry.created_at.desc()).limit(limit))).all()
    return EarningsOut(balance_paise=await svc.wallet_balance(db, user.id), jobs_done=p.jobs_done if p else 0,
                       entries=[{"kind": e.kind, "amount_paise": e.amount_paise, "memo": e.memo, "booking_id": str(e.booking_id) if e.booking_id else None,
                                 "created_at": e.created_at.isoformat()} for e in rows])


__all__ = ["customer", "provider", "ProviderService"]
