"""All ORM models. Money is integer paise. Times are UTC."""
import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, UTCDateTime, utcnow


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


def _created() -> Mapped[datetime]:
    return mapped_column(UTCDateTime, default=utcnow)


# ---- identity -------------------------------------------------------------
class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("role", "phone"), UniqueConstraint("role", "email"))
    id: Mapped[uuid.UUID] = _id()
    role: Mapped[str] = mapped_column(String(16), index=True)  # customer | provider | admin
    phone: Mapped[str | None] = mapped_column(String(15))  # E.164 without '+', e.g. 919876543210
    email: Mapped[str | None] = mapped_column(String(254))
    name: Mapped[str] = mapped_column(String(120), default="")
    photo_key: Mapped[str | None] = mapped_column(String(80))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    suspended_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    suspended_reason: Mapped[str | None] = mapped_column(String(255))
    staff_role: Mapped[str | None] = mapped_column(String(16))  # admins only: manager | verifier | support | finance (owner is ADMIN_EMAIL)
    password_hash: Mapped[str | None] = mapped_column(String(255))  # admins only; customers/providers use OTP
    failed_logins: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = _created()


class OtpCode(Base):
    __tablename__ = "otp_codes"
    __table_args__ = (Index("ix_otp_lookup", "identifier", "role"),)
    id: Mapped[uuid.UUID] = _id()
    identifier: Mapped[str] = mapped_column(String(254))
    channel: Mapped[str] = mapped_column(String(8))  # phone | email
    role: Mapped[str] = mapped_column(String(16))
    purpose: Mapped[str] = mapped_column(String(16), default="login")  # login | link
    user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # set for purpose=link
    code_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    consumed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = _created()


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    id: Mapped[uuid.UUID] = _id()  # jti
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class Address(Base):
    __tablename__ = "addresses"
    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    label: Mapped[str] = mapped_column(String(40), default="Home")
    line1: Mapped[str] = mapped_column(String(255))
    city: Mapped[str] = mapped_column(String(80), default="New Delhi")
    pincode: Mapped[str | None] = mapped_column(String(10))
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _created()


# ---- catalog --------------------------------------------------------------
class Service(Base):
    __tablename__ = "services"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(String(255), default="")
    suggested_rate_paise: Mapped[int] = mapped_column(Integer, default=30000)
    min_hours: Mapped[int] = mapped_column(Integer, default=2)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Zone(Base):
    """Serviceability area. Circle for MVP; replace with PostGIS polygon later."""
    __tablename__ = "zones"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80))
    city: Mapped[str] = mapped_column(String(80))
    center_lat: Mapped[float] = mapped_column(Float)
    center_lng: Mapped[float] = mapped_column(Float)
    radius_km: Mapped[float] = mapped_column(Float)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


# ---- providers ------------------------------------------------------------
class ProviderProfile(Base):
    __tablename__ = "provider_profiles"
    __table_args__ = (Index("ix_provider_geo", "is_online", "lat", "lng"),)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    bio: Mapped[str] = mapped_column(Text, default="")
    years_exp: Mapped[int] = mapped_column(Integer, default=0)
    languages: Mapped[str] = mapped_column(String(120), default="")
    review_status: Mapped[str] = mapped_column(String(16), default="draft", index=True)
    review_note: Mapped[str | None] = mapped_column(Text)
    submitted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    is_online: Mapped[bool] = mapped_column(Boolean, default=False)
    lat: Mapped[float | None] = mapped_column(Float)
    lng: Mapped[float | None] = mapped_column(Float)
    loc_updated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    rating_avg: Mapped[float] = mapped_column(Float, default=0.0)
    rating_count: Mapped[int] = mapped_column(Integer, default=0)
    jobs_done: Mapped[int] = mapped_column(Integer, default=0)
    offers_received: Mapped[int] = mapped_column(Integer, default=0)
    offers_accepted: Mapped[int] = mapped_column(Integer, default=0)
    user: Mapped[User] = relationship(lazy="joined")


class ProviderService(Base):
    __tablename__ = "provider_services"
    __table_args__ = (UniqueConstraint("provider_id", "service_id"),)
    id: Mapped[uuid.UUID] = _id()
    provider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id"))
    rate_paise: Mapped[int] = mapped_column(Integer)


class ProviderDocument(Base):
    __tablename__ = "provider_documents"
    id: Mapped[uuid.UUID] = _id()
    provider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    doc_type: Mapped[str] = mapped_column(String(20))  # govt_id | address_proof | certificate
    file_key: Mapped[str] = mapped_column(String(80))
    mime: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending | accepted | rejected
    note: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = _created()


class ReviewEvent(Base):
    """Audit trail of admin review decisions."""
    __tablename__ = "review_events"
    id: Mapped[uuid.UUID] = _id()
    provider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    actor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


# ---- bookings & dispatch --------------------------------------------------
class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (Index("ix_booking_cust", "customer_id", "created_at"), Index("ix_booking_prov", "provider_id", "status"))
    id: Mapped[uuid.UUID] = _id()
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    provider_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    requested_provider_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # customer-picked provider
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id"))
    address_line: Mapped[str] = mapped_column(String(255))
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    scheduled_at: Mapped[datetime | None] = mapped_column(UTCDateTime)  # None = now
    hours: Mapped[int] = mapped_column(Integer)
    rate_paise: Mapped[int] = mapped_column(Integer)
    price_paise: Mapped[int] = mapped_column(Integer)
    fee_paise: Mapped[int] = mapped_column(Integer)
    commission_paise: Mapped[int] = mapped_column(Integer, default=0)
    total_paise: Mapped[int] = mapped_column(Integer)
    note: Mapped[str] = mapped_column(String(500), default="")
    status: Mapped[str] = mapped_column(String(16), default="requested", index=True)
    pay_mode: Mapped[str | None] = mapped_column(String(8))  # online | cash
    start_code: Mapped[str] = mapped_column(String(4))
    start_attempts: Mapped[int] = mapped_column(Integer, default=0)
    cancelled_by: Mapped[str | None] = mapped_column(String(10))
    cancel_reason: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = _created()
    accepted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    confirmed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    service: Mapped[Service] = relationship(lazy="joined")


class BookingOffer(Base):
    __tablename__ = "booking_offers"
    __table_args__ = (UniqueConstraint("booking_id", "provider_id"), Index("ix_offer_provider", "provider_id", "status"))
    id: Mapped[uuid.UUID] = _id()
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id"), index=True)
    provider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(10), default="pending")  # pending|accepted|rejected|expired|taken
    distance_km: Mapped[float] = mapped_column(Float, default=0)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = _created()
    booking: Mapped[Booking] = relationship(lazy="joined")


class Payment(Base):
    __tablename__ = "payments"
    id: Mapped[uuid.UUID] = _id()
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # online | lock
    amount_paise: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(10), default="created")  # created|paid|failed|refunded
    gateway: Mapped[str] = mapped_column(String(12), default="mock")
    gateway_ref: Mapped[str | None] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = _created()


class WalletEntry(Base):
    """Append-only provider ledger. Balance = SUM(amount_paise). Never update or delete rows."""
    __tablename__ = "wallet_entries"
    id: Mapped[uuid.UUID] = _id()
    provider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    booking_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("bookings.id"))
    amount_paise: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))  # earning | commission_due | payout | adjustment
    memo: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = _created()
    __table_args__ = (UniqueConstraint("booking_id", "kind"),)  # settlement idempotency


class Review(Base):
    __tablename__ = "reviews"
    id: Mapped[uuid.UUID] = _id()
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id"), unique=True)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    provider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    rating: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(String(1000), default="")
    created_at: Mapped[datetime] = _created()


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    title: Mapped[str] = mapped_column(String(120))
    body: Mapped[str] = mapped_column(String(255), default="")
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = _created()


class SosTicket(Base):
    __tablename__ = "sos_tickets"
    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    booking_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("bookings.id"))
    status: Mapped[str] = mapped_column(String(10), default="open")
    created_at: Mapped[datetime] = _created()


class Issue(Base):
    """A report from a customer or provider: safety concern, misconduct, payment problem, policy violation..."""
    __tablename__ = "issues"
    __table_args__ = (Index("ix_issue_status", "status", "created_at"),)
    id: Mapped[uuid.UUID] = _id()
    reporter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    against_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    booking_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("bookings.id"))
    category: Mapped[str] = mapped_column(String(20))  # safety | misconduct | payment | no_show | quality | fraud | other
    description: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(14), default="open")  # open | investigating | resolved | dismissed
    admin_note: Mapped[str | None] = mapped_column(Text)  # internal, never shown to users
    resolution: Mapped[str | None] = mapped_column(String(255))  # shown to the reporter
    handled_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class AuditLog(Base):
    """Append-only trail of what the CareX team did."""
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_created", "created_at"),)
    id: Mapped[uuid.UUID] = _id()
    actor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    action: Mapped[str] = mapped_column(String(40))
    entity_type: Mapped[str] = mapped_column(String(20))
    entity_id: Mapped[str] = mapped_column(String(40))
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = _created()


class AuthEvent(Base):
    """Sign-in activity for security review (identifier is masked, no codes are ever stored)."""
    __tablename__ = "auth_events"
    __table_args__ = (Index("ix_authevent_created", "created_at"),)
    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    role: Mapped[str] = mapped_column(String(16))
    identifier: Mapped[str] = mapped_column(String(80))
    event: Mapped[str] = mapped_column(String(20))  # signup | login | otp_failed | otp_locked | blocked_suspended
    ip: Mapped[str | None] = mapped_column(String(45))
    created_at: Mapped[datetime] = _created()
