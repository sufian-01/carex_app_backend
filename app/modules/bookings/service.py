"""Booking lifecycle, dispatch and settlement.

State machine:
  requested -> accepted -> confirmed -> in_progress -> completed
  requested -> no_provider            (nobody accepted in time)
  requested|accepted|confirmed -> cancelled
Every transition goes through `transition()`; never assign `booking.status` elsewhere.
"""
import hmac
import uuid
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import utcnow
from app.core.errors import AppError, bad_request, conflict, forbidden, not_found
from app.core.geo import bbox, haversine_km
from app.core.security import gen_start_code
from app.models import (
    Booking,
    BookingOffer,
    Payment,
    ProviderProfile,
    ProviderService,
    Review,
    Service,
    User,
    WalletEntry,
)
from app.modules.bookings.gateway import gateway
from app.modules.catalog.router import zone_for
from app.modules.notifications.service import notify

ALLOWED = {
    "requested": {"accepted", "no_provider", "cancelled"},
    "accepted": {"confirmed", "cancelled"},
    "confirmed": {"in_progress", "cancelled"},
    "in_progress": {"completed"},
}
ACTIVE_PROVIDER_STATES = ("accepted", "confirmed", "in_progress")


def transition(b: Booking, to: str) -> None:
    if to not in ALLOWED.get(b.status, set()):
        raise conflict("bad_state", f"Cannot move booking from '{b.status}' to '{to}'")
    b.status = to


def lock_amount(b: Booking) -> int:
    """Advance held for pay-after-service bookings. Zero until a real payment gateway is enabled."""
    return min(settings.cash_lock_paise, b.total_paise) if settings.online_payments else 0


def money(price: int) -> tuple[int, int, int]:
    """(fee, commission, total) for a service price."""
    return settings.platform_fee_paise, price * settings.commission_bps // 10000, price + settings.platform_fee_paise


# ---- search & dispatch ----------------------------------------------------
async def find_candidates(db: AsyncSession, service: Service, lat: float, lng: float, *, online_only: bool,
                          only: uuid.UUID | None = None, exclude_busy: bool = True):
    """Approved providers offering `service` within the search radius, nearest first."""
    min_lat, max_lat, min_lng, max_lng = bbox(lat, lng, settings.search_radius_km)
    q = (select(ProviderProfile, ProviderService.rate_paise)
         .join(ProviderService, ProviderService.provider_id == ProviderProfile.user_id)
         .where(ProviderService.service_id == service.id, ProviderProfile.review_status == "approved",
                ProviderProfile.lat.between(min_lat, max_lat), ProviderProfile.lng.between(min_lng, max_lng)))
    if online_only:
        q = q.where(ProviderProfile.is_online.is_(True))
    if only:
        q = q.where(ProviderProfile.user_id == only)
    rows = (await db.execute(q)).unique().all()
    busy: set[uuid.UUID] = set()
    if exclude_busy and rows:
        busy = set((await db.scalars(select(Booking.provider_id).where(
            Booking.provider_id.in_([p.user_id for p, _ in rows]), Booking.status.in_(ACTIVE_PROVIDER_STATES),
            Booking.scheduled_at.is_(None)))).all())
    out = []
    for p, rate in rows:
        if p.user_id in busy or not p.user.is_active:
            continue
        d = haversine_km(lat, lng, p.lat, p.lng)
        if d <= settings.search_radius_km:
            out.append((p, rate, d))
    out.sort(key=lambda t: (round(t[2], 1), -t[0].rating_avg))
    return out


async def create_booking(db: AsyncSession, customer: User, *, service_slug: str, address_line: str, lat: float, lng: float,
                         hours: int, scheduled_at, note: str, provider_id: uuid.UUID | None) -> Booking:
    service = await db.scalar(select(Service).where(Service.slug == service_slug, Service.active.is_(True)))
    if service is None:
        raise not_found("Service")
    if hours < service.min_hours or hours > 12:
        raise bad_request("bad_hours", f"Choose between {service.min_hours} and 12 hours")
    now = utcnow()
    if scheduled_at is not None and not (now + timedelta(minutes=30) <= scheduled_at <= now + timedelta(days=14)):
        raise bad_request("bad_schedule", "Schedule between 30 minutes and 14 days from now")
    if await zone_for(db, lat, lng) is None:
        raise AppError(422, "not_serviceable", "We do not serve this address yet")
    # one open request per customer at a time (prevents spam / double-tap)
    open_ = await db.scalar(select(func.count()).select_from(Booking).where(
        Booking.customer_id == customer.id, Booking.status.in_(("requested", "accepted")), Booking.scheduled_at.is_(None)))
    if scheduled_at is None and open_:
        raise conflict("open_request", "You already have a request in progress")

    cands = await find_candidates(db, service, lat, lng, online_only=scheduled_at is None, only=provider_id)
    if provider_id and not cands:
        raise conflict("provider_unavailable", "That provider is not available right now")
    rate = cands[0][1] if provider_id and cands else service.suggested_rate_paise
    price = rate * hours
    fee, commission, total = money(price)
    b = Booking(customer_id=customer.id, requested_provider_id=provider_id, service_id=service.id, address_line=address_line,
                lat=lat, lng=lng, scheduled_at=scheduled_at, hours=hours, rate_paise=rate, price_paise=price,
                fee_paise=fee, commission_paise=commission, total_paise=total, note=note, start_code=gen_start_code())
    db.add(b)
    await db.flush()
    await db.refresh(b, ["service"])
    targets = cands[: (1 if provider_id else settings.offer_fanout)]
    if not targets:
        b.status = "no_provider"
        return b
    expires = now + timedelta(seconds=settings.offer_ttl_sec)
    for p, _, d in targets:
        db.add(BookingOffer(booking_id=b.id, provider_id=p.user_id, distance_km=round(d, 2), expires_at=expires))
        p.offers_received += 1
        await notify(db, p.user_id, "offer.new", "New request nearby", f"{service.name} · {hours} hrs", {"booking_id": str(b.id)})
    return b


async def sweep(db: AsyncSession, *, booking_id: uuid.UUID | None = None) -> None:
    """Lazy expiry (also callable from a worker). Expired offers -> 'expired'; requests with no live offer -> no_provider."""
    now = utcnow()
    await db.execute(update(BookingOffer).where(BookingOffer.status == "pending", BookingOffer.expires_at < now)
                     .values(status="expired"))
    q = select(Booking).where(Booking.status == "requested")
    if booking_id:
        q = q.where(Booking.id == booking_id)
    for b in (await db.scalars(q)).all():
        live = await db.scalar(select(func.count()).select_from(BookingOffer).where(
            BookingOffer.booking_id == b.id, BookingOffer.status == "pending"))
        if not live:
            transition(b, "no_provider")
            await notify(db, b.customer_id, "booking.no_provider", "No provider available", "Try again or pick another provider.", {"booking_id": str(b.id)})


async def accept_offer(db: AsyncSession, provider: User, offer_id: uuid.UUID) -> Booking:
    await sweep(db)
    offer = await db.get(BookingOffer, offer_id)
    if offer is None or offer.provider_id != provider.id:
        raise not_found("Offer")
    if offer.status != "pending":
        raise conflict("offer_closed", "This request is no longer available")
    now = utcnow()
    # first accept wins: conditional UPDATE is atomic on Postgres and SQLite
    res = await db.execute(update(Booking).where(Booking.id == offer.booking_id, Booking.status == "requested",
                                                 Booking.provider_id.is_(None))
                           .values(provider_id=provider.id, status="accepted", accepted_at=now))
    if res.rowcount != 1:
        offer.status = "taken"
        await db.commit()
        raise conflict("already_taken", "Another provider accepted this request first")
    offer.status = "accepted"
    await db.execute(update(BookingOffer).where(BookingOffer.booking_id == offer.booking_id, BookingOffer.id != offer.id,
                                                BookingOffer.status == "pending").values(status="taken"))
    prof = await db.get(ProviderProfile, provider.id)
    prof.offers_accepted += 1
    b = await db.get(Booking, offer.booking_id, populate_existing=True)
    await notify(db, b.customer_id, "booking.accepted", f"{provider.name or 'A provider'} accepted", "Confirm payment to lock your booking.", {"booking_id": str(b.id)})
    return b


async def reject_offer(db: AsyncSession, provider: User, offer_id: uuid.UUID) -> None:
    offer = await db.get(BookingOffer, offer_id)
    if offer is None or offer.provider_id != provider.id:
        raise not_found("Offer")
    if offer.status == "pending":
        offer.status = "rejected"
    await sweep(db, booking_id=offer.booking_id)


# ---- payment --------------------------------------------------------------
async def pay(db: AsyncSession, customer: User, b: Booking, mode: str) -> Booking:
    if b.customer_id != customer.id:
        raise not_found("Booking")
    if b.status != "accepted":
        raise conflict("bad_state", "Payment is possible only after a provider accepts")
    if mode == "online" and not settings.online_payments:
        raise conflict("online_unavailable", "Online payment is not available yet. Choose pay after service.")
    lock = lock_amount(b)
    if mode == "online" or lock > 0:
        amount, kind = (b.total_paise, "online") if mode == "online" else (lock, "lock")
        ref = gateway.capture(amount)  # real gateway: create order, confirm in webhook
        db.add(Payment(booking_id=b.id, kind=kind, amount_paise=amount, status="paid", gateway=gateway.name, gateway_ref=ref))
    b.pay_mode = mode
    b.confirmed_at = utcnow()
    transition(b, "confirmed")
    await notify(db, b.provider_id, "booking.confirmed", "Booking confirmed", "Head to the customer.", {"booking_id": str(b.id)})
    return b


async def _refund(db: AsyncSession, b: Booking, keep_paise: int) -> None:
    pays = (await db.scalars(select(Payment).where(Payment.booking_id == b.id, Payment.status == "paid"))).all()
    for p in pays:
        refund = max(p.amount_paise - keep_paise, 0)
        if refund:
            gateway.refund(p.gateway_ref or "", refund)
        p.status = "refunded"
        keep_paise = max(keep_paise - p.amount_paise, 0)


async def cancel(db: AsyncSession, user: User, b: Booking, reason: str | None) -> Booking:
    by = "customer" if user.id == b.customer_id else "provider" if user.id == b.provider_id else None
    if by is None:
        raise not_found("Booking")
    now = utcnow()
    paid_window_over = b.confirmed_at is not None and (now - b.confirmed_at).total_seconds() > settings.cancel_free_window_sec
    keep = b.fee_paise if (by == "customer" and paid_window_over) else 0  # late customer cancel forfeits platform fee
    transition(b, "cancelled")
    b.cancelled_by, b.cancel_reason = by, (reason or "")[:255]
    await _refund(db, b, keep)
    await db.execute(update(BookingOffer).where(BookingOffer.booking_id == b.id, BookingOffer.status == "pending").values(status="expired"))
    other = b.provider_id if by == "customer" else b.customer_id
    if other:
        await notify(db, other, "booking.cancelled", "Booking cancelled", f"Cancelled by {by}.", {"booking_id": str(b.id)})
    return b


# ---- service delivery -----------------------------------------------------
async def start(db: AsyncSession, provider: User, b: Booking, code: str) -> Booking:
    if b.provider_id != provider.id:
        raise not_found("Booking")
    if b.status != "confirmed":
        raise conflict("bad_state", "Booking is not ready to start")
    if b.start_attempts >= 5:
        raise AppError(429, "code_locked", "Too many wrong codes. Contact support.")
    b.start_attempts += 1
    if not hmac.compare_digest(b.start_code, code):
        await db.commit()
        raise bad_request("wrong_code", "That code is not right")
    b.started_at = utcnow()
    transition(b, "in_progress")
    return b


async def complete(db: AsyncSession, provider: User, b: Booking) -> Booking:
    if b.provider_id != provider.id:
        raise not_found("Booking")
    transition(b, "completed")
    b.completed_at = utcnow()
    # Settlement (idempotent via UNIQUE(booking_id, kind)):
    #  online: platform holds `total`; provider is owed price - commission.
    #  cash:   provider collected total - lock in cash; platform holds `lock`; provider keeps price - commission,
    #          so provider owes the platform (total - lock) - (price - commission) = fee + commission - lock.
    if b.pay_mode == "online":
        db.add(WalletEntry(provider_id=provider.id, booking_id=b.id, amount_paise=b.price_paise - b.commission_paise,
                           kind="earning", memo="Online booking"))
    else:
        lock = lock_amount(b)
        db.add(WalletEntry(provider_id=provider.id, booking_id=b.id,
                           amount_paise=-(b.fee_paise + b.commission_paise - lock), kind="commission_due", memo="Cash booking"))
    prof = await db.get(ProviderProfile, provider.id)
    prof.jobs_done += 1
    await notify(db, b.customer_id, "booking.completed", "Service completed", "Rate your experience.", {"booking_id": str(b.id)})
    return b


async def add_review(db: AsyncSession, customer: User, b: Booking, rating: int, text: str) -> Review:
    if b.customer_id != customer.id:
        raise not_found("Booking")
    if b.status != "completed":
        raise conflict("bad_state", "You can review after the service is completed")
    if await db.scalar(select(Review.id).where(Review.booking_id == b.id)):
        raise conflict("already_reviewed", "You already reviewed this booking")
    r = Review(booking_id=b.id, customer_id=customer.id, provider_id=b.provider_id, rating=rating, text=text.strip())
    db.add(r)
    prof = await db.get(ProviderProfile, b.provider_id)
    prof.rating_avg = (prof.rating_avg * prof.rating_count + rating) / (prof.rating_count + 1)
    prof.rating_count += 1
    return r


async def wallet_balance(db: AsyncSession, provider_id: uuid.UUID) -> int:
    return int(await db.scalar(select(func.coalesce(func.sum(WalletEntry.amount_paise), 0)).where(WalletEntry.provider_id == provider_id)))


def ensure_owner_view(b: Booking, user: User) -> None:
    if user.id not in (b.customer_id, b.provider_id):
        raise forbidden("Not your booking")
