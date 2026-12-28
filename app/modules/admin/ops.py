"""CareX team operations: dashboard, people, bookings, issues, logs, team, catalog, wallet dues."""
import re
import uuid
from datetime import timedelta

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update

from app.core.audit import audit
from app.core.db import utcnow
from app.core.deps import DB, Admin
from app.core.errors import AppError, bad_request, conflict, not_found
from app.models import AuditLog, AuthEvent, Booking, BookingOffer, Issue, Payment, ProviderProfile, RefreshToken, Service, SosTicket, User, WalletEntry, Zone
from app.modules.admin.perms import ASSIGNABLE, ROLES, Perm, is_owner, perms_of, role_of
from app.modules.bookings import service as svc
from app.modules.notifications.service import notify
from app.modules.providers.router import build_profile

router = APIRouter(prefix="/admin", tags=["admin-ops"])
Suspender = Perm("people.suspend")
Canceller = Perm("bookings.cancel")
IssueHandler = Perm("issues.handle")
LogReader = Perm("logs.read")
CatalogEditor = Perm("catalog.edit")
Finance = Perm("wallet.adjust")
TeamOwner = Perm("team.manage")
Limit = Query(default=50, ge=1, le=200)


def _iso(d):
    return d.isoformat() if d else None


_is_owner = is_owner


@router.get("/me")
async def me(admin: Admin):
    return {"id": str(admin.id), "name": admin.name, "email": admin.email, "phone": admin.phone, "is_owner": _is_owner(admin), "role": role_of(admin),
            "role_label": ROLES[role_of(admin)]["label"], "permissions": sorted(perms_of(admin)), "has_password": bool(admin.password_hash)}


# ---------------------------------------------------------------- dashboard
@router.get("/stats")
async def stats(db: DB, _: Admin):
    now = utcnow()
    day, week = now - timedelta(days=1), now - timedelta(days=7)

    async def count(model, *where):
        return int(await db.scalar(select(func.count()).select_from(model).where(*where)) or 0)

    prov = dict((await db.execute(select(ProviderProfile.review_status, func.count()).group_by(ProviderProfile.review_status))).all())
    book = dict((await db.execute(select(Booking.status, func.count()).group_by(Booking.status))).all())
    money = (await db.execute(select(func.coalesce(func.sum(Booking.total_paise), 0), func.coalesce(func.sum(Booking.commission_paise + Booking.fee_paise), 0))
                              .where(Booking.status == "completed"))).one()
    bal = (select(WalletEntry.provider_id, func.sum(WalletEntry.amount_paise).label("b")).group_by(WalletEntry.provider_id).subquery())
    owing = (await db.execute(select(func.count(), func.coalesce(func.sum(bal.c.b), 0)).where(bal.c.b < 0))).one()
    return {
        "customers": await count(User, User.role == "customer"),
        "customers_new_7d": await count(User, User.role == "customer", User.created_at > week),
        "providers": sum(prov.values()), "providers_by_status": prov,
        "providers_online": await count(ProviderProfile, ProviderProfile.is_online.is_(True)),
        "suspended": await count(User, User.is_active.is_(False), User.role != "admin"),
        "bookings_by_status": book, "bookings_24h": await count(Booking, Booking.created_at > day), "bookings_7d": await count(Booking, Booking.created_at > week),
        "completed_value_paise": int(money[0]), "carex_revenue_paise": int(money[1]),
        "open_issues": await count(Issue, Issue.status.in_(("open", "investigating"))),
        "open_safety_issues": await count(Issue, Issue.status.in_(("open", "investigating")), Issue.category.in_(("safety", "fraud"))),
        "open_sos": await count(SosTicket, SosTicket.status == "open"),
        "providers_owing": int(owing[0]), "dues_paise": -int(owing[1]),
    }


# ---------------------------------------------------------------- people
@router.get("/users")
async def users(db: DB, _: Admin, role: str = Query(pattern="^(customer|provider)$"), q: str = "", status: str = "all",
                review: str = "all", limit: int = Limit, offset: int = 0):
    cond = [User.role == role]
    if q.strip():
        s = f"%{q.strip()}%"
        digits = re.sub(r"\D", "", q)
        cond.append(or_(User.name.ilike(s), User.email.ilike(s), *([User.phone.like(f"%{digits}%")] if digits else [])))
    if status == "suspended":
        cond.append(User.is_active.is_(False))
    elif status == "active":
        cond.append(User.is_active.is_(True))
    base = select(User).where(*cond)
    if role == "provider" and review != "all":
        base = base.join(ProviderProfile, ProviderProfile.user_id == User.id).where(ProviderProfile.review_status == review)
    total = int(await db.scalar(select(func.count()).select_from(base.subquery())) or 0)
    rows = (await db.scalars(base.order_by(User.created_at.desc()).limit(limit).offset(offset))).all()
    items = []
    for u in rows:
        it = {"id": str(u.id), "name": u.name, "phone": u.phone, "email": u.email, "is_active": u.is_active, "created_at": _iso(u.created_at)}
        if role == "provider":
            p = await db.get(ProviderProfile, u.id)
            it |= {"review_status": p.review_status if p else None, "rating": round(p.rating_avg, 2) if p else 0, "jobs_done": p.jobs_done if p else 0,
                   "is_online": bool(p and p.is_online), "submitted_at": _iso(p.submitted_at) if p else None}
        else:
            it["bookings"] = int(await db.scalar(select(func.count()).select_from(Booking).where(Booking.customer_id == u.id)) or 0)
        items.append(it)
    return {"total": total, "items": items}


def _brow(b: Booking) -> dict:
    return {"id": str(b.id), "status": b.status, "service": b.service.name, "total_paise": b.total_paise, "pay_mode": b.pay_mode,
            "created_at": _iso(b.created_at), "scheduled_at": _iso(b.scheduled_at), "customer_id": str(b.customer_id),
            "provider_id": str(b.provider_id) if b.provider_id else None}


@router.get("/users/{uid}")
async def user_detail(uid: uuid.UUID, db: DB, _: Admin):
    u = await db.get(User, uid)
    if u is None or u.role == "admin":
        raise not_found("User")
    out = {"id": str(u.id), "role": u.role, "name": u.name, "phone": u.phone, "email": u.email, "is_active": u.is_active, "created_at": _iso(u.created_at),
           "suspended_at": _iso(u.suspended_at), "suspended_reason": u.suspended_reason, "photo_url": f"/v1/media/{u.photo_key}" if u.photo_key else None}
    if u.role == "provider":
        out["profile"] = (await build_profile(db, u)).model_dump()
        out["wallet_balance_paise"] = await svc.wallet_balance(db, u.id)
        from app.core.storage import storage
        from app.models import ProviderDocument

        docs = (await db.scalars(select(ProviderDocument).where(ProviderDocument.provider_id == u.id))).all()
        out["file_ok"] = {str(d.id): await storage.exists(d.file_key) for d in docs}
    bks = (await db.scalars(select(Booking).where(or_(Booking.customer_id == uid, Booking.provider_id == uid)).order_by(Booking.created_at.desc()).limit(15))).all()
    out["bookings"] = [_brow(b) for b in bks]
    iss = (await db.scalars(select(Issue).where(or_(Issue.reporter_id == uid, Issue.against_id == uid)).order_by(Issue.created_at.desc()).limit(20))).all()
    out["issues"] = [{"id": str(i.id), "category": i.category, "status": i.status, "created_at": _iso(i.created_at), "direction": "filed" if i.reporter_id == uid else "against"} for i in iss]
    ev = (await db.scalars(select(AuthEvent).where(AuthEvent.user_id == uid).order_by(AuthEvent.created_at.desc()).limit(10))).all()
    out["auth_events"] = [{"event": e.event, "ip": e.ip, "created_at": _iso(e.created_at)} for e in ev]
    return out


class Reason(BaseModel):
    reason: str = Field(min_length=5, max_length=255)


@router.post("/users/{uid}/suspend")
async def suspend(uid: uuid.UUID, body: Reason, db: DB, admin: Suspender):
    u = await db.get(User, uid)
    if u is None or u.role == "admin":
        raise not_found("User")
    u.is_active, u.suspended_at, u.suspended_reason = False, utcnow(), body.reason
    await db.execute(update(RefreshToken).where(RefreshToken.user_id == uid).values(revoked=True))  # kicks them out
    p = await db.get(ProviderProfile, uid)
    if p:
        p.is_online = False
    audit(db, admin, "user.suspend", "user", uid, reason=body.reason, role=u.role)
    return {"ok": True}


@router.post("/users/{uid}/unsuspend")
async def unsuspend(uid: uuid.UUID, db: DB, admin: Suspender):
    u = await db.get(User, uid)
    if u is None or u.role == "admin":
        raise not_found("User")
    u.is_active, u.suspended_at, u.suspended_reason = True, None, None
    audit(db, admin, "user.unsuspend", "user", uid, role=u.role)
    return {"ok": True}


# ---------------------------------------------------------------- bookings
@router.get("/bookings")
async def bookings(db: DB, _: Admin, status: str = "all", q: str = "", limit: int = Limit, offset: int = 0):
    base = select(Booking)
    if status != "all":
        base = base.where(Booking.status == status)
    if q.strip():
        s = f"%{q.strip()}%"
        ids = select(User.id).where(or_(User.name.ilike(s), User.phone.like(s), User.email.ilike(s)))
        base = base.where(or_(Booking.customer_id.in_(ids), Booking.provider_id.in_(ids), Booking.address_line.ilike(s)))
    total = int(await db.scalar(select(func.count()).select_from(base.subquery())) or 0)
    rows = (await db.scalars(base.order_by(Booking.created_at.desc()).limit(limit).offset(offset))).all()
    names = {u.id: u.name for u in (await db.scalars(select(User).where(User.id.in_({b.customer_id for b in rows} | {b.provider_id for b in rows if b.provider_id})))).all()}
    return {"total": total, "items": [_brow(b) | {"customer": names.get(b.customer_id, ""), "provider": names.get(b.provider_id, "") if b.provider_id else None} for b in rows]}


@router.get("/bookings/{bid}")
async def booking_detail(bid: uuid.UUID, db: DB, _: Admin):
    b = await db.get(Booking, bid)
    if b is None:
        raise not_found("Booking")
    cust, prov = await db.get(User, b.customer_id), (await db.get(User, b.provider_id) if b.provider_id else None)
    pays = (await db.scalars(select(Payment).where(Payment.booking_id == bid))).all()
    offers = (await db.scalars(select(BookingOffer).where(BookingOffer.booking_id == bid))).all()
    ledger = (await db.scalars(select(WalletEntry).where(WalletEntry.booking_id == bid))).all()
    iss = (await db.scalars(select(Issue).where(Issue.booking_id == bid))).all()
    onames = {u.id: u.name for u in (await db.scalars(select(User).where(User.id.in_([o.provider_id for o in offers] or [uuid.uuid4()])))).all()}
    party = lambda u: {"id": str(u.id), "name": u.name, "phone": u.phone, "email": u.email} if u else None  # noqa: E731
    return _brow(b) | {
        "customer": party(cust), "provider": party(prov), "address_line": b.address_line, "lat": b.lat, "lng": b.lng, "hours": b.hours, "note": b.note,
        "price_paise": b.price_paise, "fee_paise": b.fee_paise, "commission_paise": b.commission_paise, "cancelled_by": b.cancelled_by, "cancel_reason": b.cancel_reason,
        "timeline": {"created": _iso(b.created_at), "accepted": _iso(b.accepted_at), "confirmed": _iso(b.confirmed_at), "started": _iso(b.started_at), "completed": _iso(b.completed_at)},
        "payments": [{"kind": p.kind, "amount_paise": p.amount_paise, "status": p.status, "gateway": p.gateway, "created_at": _iso(p.created_at)} for p in pays],
        "offers": [{"provider": onames.get(o.provider_id, ""), "status": o.status, "distance_km": o.distance_km} for o in offers],
        "ledger": [{"kind": e.kind, "amount_paise": e.amount_paise, "memo": e.memo} for e in ledger],
        "issues": [{"id": str(i.id), "category": i.category, "status": i.status} for i in iss],
    }


@router.post("/bookings/{bid}/cancel")
async def admin_cancel(bid: uuid.UUID, body: Reason, db: DB, admin: Canceller):
    b = await db.get(Booking, bid)
    if b is None:
        raise not_found("Booking")
    svc.transition(b, "cancelled")
    b.cancelled_by, b.cancel_reason = "admin", body.reason
    await svc._refund(db, b, 0)  # noqa: SLF001
    await db.execute(update(BookingOffer).where(BookingOffer.booking_id == b.id, BookingOffer.status == "pending").values(status="expired"))
    for uid in (b.customer_id, b.provider_id):
        if uid:
            await notify(db, uid, "booking.cancelled", "Booking cancelled by CareX", body.reason, {"booking_id": str(b.id)})
    audit(db, admin, "booking.cancel", "booking", bid, reason=body.reason)
    return {"ok": True}


# ---------------------------------------------------------------- issues
class IssuePatch(BaseModel):
    status: str | None = Field(default=None, pattern="^(open|investigating|resolved|dismissed)$")
    admin_note: str | None = Field(default=None, max_length=3000)
    resolution: str | None = Field(default=None, max_length=255)


def _irow(i: Issue, names: dict) -> dict:
    return {"id": str(i.id), "category": i.category, "status": i.status, "created_at": _iso(i.created_at), "updated_at": _iso(i.updated_at),
            "reporter_id": str(i.reporter_id), "reporter": names.get(i.reporter_id, ""), "against_id": str(i.against_id) if i.against_id else None,
            "against": names.get(i.against_id, "") if i.against_id else None, "booking_id": str(i.booking_id) if i.booking_id else None}


async def _names(db, ids):
    ids = [i for i in ids if i]
    return {u.id: f"{u.name or '(no name)'} · {u.role}" for u in (await db.scalars(select(User).where(User.id.in_(ids or [uuid.uuid4()])))).all()}


@router.get("/issues")
async def issues(db: DB, _: Admin, status: str = "open", category: str = "all", limit: int = Limit, offset: int = 0):
    base = select(Issue)
    if status == "active":
        base = base.where(Issue.status.in_(("open", "investigating")))
    elif status != "all":
        base = base.where(Issue.status == status)
    if category != "all":
        base = base.where(Issue.category == category)
    total = int(await db.scalar(select(func.count()).select_from(base.subquery())) or 0)
    rows = (await db.scalars(base.order_by(Issue.created_at.desc()).limit(limit).offset(offset))).all()
    names = await _names(db, {i.reporter_id for i in rows} | {i.against_id for i in rows})
    return {"total": total, "items": [_irow(i, names) for i in rows]}


@router.get("/issues/{iid}")
async def issue_detail(iid: uuid.UUID, db: DB, _: Admin):
    i = await db.get(Issue, iid)
    if i is None:
        raise not_found("Issue")
    names = await _names(db, {i.reporter_id, i.against_id, i.handled_by})
    return _irow(i, names) | {"description": i.description, "admin_note": i.admin_note, "resolution": i.resolution,
                              "handled_by": names.get(i.handled_by) if i.handled_by else None}


@router.patch("/issues/{iid}")
async def issue_update(iid: uuid.UUID, body: IssuePatch, db: DB, admin: IssueHandler):
    i = await db.get(Issue, iid)
    if i is None:
        raise not_found("Issue")
    changes = body.model_dump(exclude_none=True)
    if changes.get("status") in ("resolved", "dismissed") and not (changes.get("resolution") or i.resolution):
        raise bad_request("resolution_required", "Add a short resolution message for the reporter")
    for k, v in changes.items():
        setattr(i, k, v)
    i.handled_by, i.updated_at = admin.id, utcnow()
    audit(db, admin, "issue.update", "issue", iid, **{k: v for k, v in changes.items() if k != "admin_note"})
    if "status" in changes:
        await notify(db, i.reporter_id, "issue.update", "Update on your report", i.resolution or f"Status: {i.status}", {"issue_id": str(i.id)})
    return {"ok": True}


# ---------------------------------------------------------------- logs
@router.get("/audit")
async def audit_log(db: DB, _: LogReader, action: str = "", actor_id: uuid.UUID | None = None, limit: int = Limit, offset: int = 0):
    base = select(AuditLog)
    if actor_id:
        base = base.where(AuditLog.actor_id == actor_id)
    if action:
        base = base.where(AuditLog.action.like(f"{action}%"))
    total = int(await db.scalar(select(func.count()).select_from(base.subquery())) or 0)
    rows = (await db.scalars(base.order_by(AuditLog.created_at.desc()).limit(limit).offset(offset))).all()
    names = await _names(db, {r.actor_id for r in rows})
    return {"total": total, "items": [{"id": str(r.id), "actor": names.get(r.actor_id, ""), "action": r.action, "entity_type": r.entity_type,
                                       "entity_id": r.entity_id, "meta": r.meta, "created_at": _iso(r.created_at)} for r in rows]}


@router.get("/security-events")
async def security_events(db: DB, _: LogReader, event: str = "all", limit: int = Limit, offset: int = 0):
    base = select(AuthEvent)
    if event != "all":
        base = base.where(AuthEvent.event == event)
    total = int(await db.scalar(select(func.count()).select_from(base.subquery())) or 0)
    rows = (await db.scalars(base.order_by(AuthEvent.created_at.desc()).limit(limit).offset(offset))).all()
    return {"total": total, "items": [{"id": str(e.id), "event": e.event, "role": e.role, "identifier": e.identifier, "ip": e.ip,
                                       "user_id": str(e.user_id) if e.user_id else None, "created_at": _iso(e.created_at)} for e in rows]}


# ---------------------------------------------------------------- team
class AdminIn(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    role: str = Field(default="support")


class AdminRole(BaseModel):
    role: str


def _arow(a: User) -> dict:
    return {"id": str(a.id), "name": a.name, "email": a.email, "is_active": a.is_active, "is_owner": _is_owner(a), "role": role_of(a), "role_label": ROLES[role_of(a)]["label"],
            "has_password": bool(a.password_hash), "created_at": _iso(a.created_at), "removed_at": _iso(a.suspended_at) if not a.is_active else None}


@router.get("/roles")
async def roles(_: Admin):
    return [{"id": k, "label": v["label"], "about": v["about"], "perms": sorted(v["perms"])} for k, v in ROLES.items()]


@router.get("/admins")
async def admins(db: DB, _: Admin):
    """Everyone on the team can see the team. Only the owner can change it."""
    rows = (await db.scalars(select(User).where(User.role == "admin").order_by(User.created_at))).all()
    return [_arow(a) for a in rows]


@router.post("/admins", status_code=201)
async def add_admin(body: AdminIn, db: DB, admin: TeamOwner):
    from app.modules.auth.service import normalize_identifier

    if body.role not in ASSIGNABLE:
        raise bad_request("bad_role", f"Role must be one of: {', '.join(ASSIGNABLE)}")
    channel, ident = normalize_identifier(body.email)
    if channel != "email":
        raise bad_request("email_required", "Use an email address")
    u = await db.scalar(select(User).where(User.role == "admin", User.email == ident))
    if u is not None:
        if u.is_active:
            raise conflict("exists", "That person is already on the team")
        u.is_active, u.suspended_at, u.suspended_reason, u.staff_role, u.password_hash, u.failed_logins, u.locked_until = True, None, None, body.role, None, 0, None
        audit(db, admin, "admin.restore", "user", u.id, email=ident, role=body.role)
        return {"id": str(u.id), "restored": True}
    u = User(role="admin", email=ident, name="", staff_role=body.role)
    db.add(u)
    await db.flush()
    audit(db, admin, "admin.add", "user", u.id, email=ident, role=body.role)
    return {"id": str(u.id), "restored": False}


@router.patch("/admins/{aid}")
async def change_role(aid: uuid.UUID, body: AdminRole, db: DB, admin: TeamOwner):
    a = await db.get(User, aid)
    if a is None or a.role != "admin":
        raise not_found("Team member")
    if _is_owner(a):
        raise conflict("owner", "The owner's role cannot be changed")
    if body.role not in ASSIGNABLE:
        raise bad_request("bad_role", f"Role must be one of: {', '.join(ASSIGNABLE)}")
    old, a.staff_role = role_of(a), body.role
    audit(db, admin, "admin.role", "user", aid, old=old, new=body.role)
    return {"ok": True}


@router.post("/admins/{aid}/remove")
async def remove_admin(aid: uuid.UUID, db: DB, admin: TeamOwner):
    """Take away access. They are signed out at once, their password is erased and their email can no longer receive a sign-in code."""
    a = await db.get(User, aid)
    if a is None or a.role != "admin":
        raise not_found("Team member")
    if _is_owner(a):
        raise conflict("owner", "The owner account cannot be removed")
    a.is_active, a.suspended_at, a.suspended_reason, a.password_hash = False, utcnow(), "removed from team", None
    await db.execute(update(RefreshToken).where(RefreshToken.user_id == aid).values(revoked=True))
    audit(db, admin, "admin.remove", "user", aid, email=a.email)
    return {"ok": True}


@router.post("/admins/{aid}/reset-password")
async def reset_password(aid: uuid.UUID, db: DB, admin: TeamOwner):
    a = await db.get(User, aid)
    if a is None or a.role != "admin":
        raise not_found("Team member")
    a.password_hash, a.failed_logins, a.locked_until = None, 0, None
    await db.execute(update(RefreshToken).where(RefreshToken.user_id == aid).values(revoked=True))
    audit(db, admin, "admin.reset_password", "user", aid)
    return {"ok": True}


@router.get("/admins/{aid}/activity")
async def admin_activity(aid: uuid.UUID, db: DB, viewer: Admin):
    """What this team member has done: recent actions, totals and sign-ins. Visible to the owner and managers only."""
    if not (_is_owner(viewer) or "logs.read" in perms_of(viewer) or viewer.id == aid):
        raise AppError(403, "forbidden", "Only the owner and managers can view team activity")
    a = await db.get(User, aid)
    if a is None or a.role != "admin":
        raise not_found("Team member")
    rows = (await db.scalars(select(AuditLog).where(AuditLog.actor_id == aid).order_by(AuditLog.created_at.desc()).limit(100))).all()
    totals = dict((await db.execute(select(AuditLog.action, func.count()).where(AuditLog.actor_id == aid).group_by(AuditLog.action))).all())
    ev = (await db.scalars(select(AuthEvent).where(AuthEvent.user_id == aid).order_by(AuthEvent.created_at.desc()).limit(20))).all()
    return {"member": _arow(a), "totals": totals,
            "recent": [{"id": str(r.id), "action": r.action, "entity_type": r.entity_type, "entity_id": r.entity_id, "meta": r.meta, "created_at": _iso(r.created_at)} for r in rows],
            "sign_ins": [{"event": e.event, "ip": e.ip, "created_at": _iso(e.created_at)} for e in ev]}


class PasswordIn(BaseModel):
    password: str = Field(min_length=10, max_length=128)
    current_password: str | None = Field(default=None, max_length=128)


@router.post("/me/password")
async def set_password(body: PasswordIn, db: DB, admin: Admin):
    """Set or change your own password (you can always still sign in with an emailed code)."""
    from app.core.passwords import check_strength, hash_password, verify_password

    if admin.password_hash and not verify_password(body.current_password or "", admin.password_hash):
        raise bad_request("wrong_password", "Your current password is not right")
    weak = check_strength(body.password)
    if weak:
        raise bad_request("weak_password", weak)
    admin.password_hash, admin.failed_logins, admin.locked_until = hash_password(body.password), 0, None
    audit(db, admin, "admin.set_password", "user", admin.id)
    return {"ok": True}


# ---------------------------------------------------------------- catalog
class ServicePatch(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=80)
    description: str | None = Field(default=None, max_length=255)
    suggested_rate_paise: int | None = Field(default=None, ge=5000, le=500000)
    min_hours: int | None = Field(default=None, ge=1, le=12)
    active: bool | None = None


class ServiceNew(BaseModel):
    slug: str = Field(pattern="^[a-z0-9-]{2,40}$")
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=255)
    suggested_rate_paise: int = Field(ge=5000, le=500000)
    min_hours: int = Field(default=2, ge=1, le=12)


@router.get("/services")
async def all_services(db: DB, _: Admin):
    return [{"id": s.id, "slug": s.slug, "name": s.name, "description": s.description, "suggested_rate_paise": s.suggested_rate_paise,
             "min_hours": s.min_hours, "active": s.active} for s in (await db.scalars(select(Service).order_by(Service.id))).all()]


@router.post("/services", status_code=201)
async def add_service(body: ServiceNew, db: DB, admin: CatalogEditor):
    if await db.scalar(select(Service.id).where(Service.slug == body.slug)):
        raise conflict("exists", "That service id already exists")
    s = Service(**body.model_dump())
    db.add(s)
    await db.flush()
    audit(db, admin, "service.add", "service", s.id, slug=s.slug)
    return {"id": s.id}


@router.patch("/services/{sid}")
async def patch_service(sid: int, body: ServicePatch, db: DB, admin: CatalogEditor):
    s = await db.get(Service, sid)
    if s is None:
        raise not_found("Service")
    ch = body.model_dump(exclude_none=True)
    for k, v in ch.items():
        setattr(s, k, v)
    audit(db, admin, "service.update", "service", sid, **ch)
    return {"ok": True}


class ZoneIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    city: str = Field(min_length=2, max_length=80)
    center_lat: float = Field(ge=-90, le=90)
    center_lng: float = Field(ge=-180, le=180)
    radius_km: float = Field(gt=0, le=100)
    active: bool = True


class ZonePatch(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=80)
    center_lat: float | None = Field(default=None, ge=-90, le=90)
    center_lng: float | None = Field(default=None, ge=-180, le=180)
    radius_km: float | None = Field(default=None, gt=0, le=100)
    active: bool | None = None


@router.get("/zones")
async def zones(db: DB, _: Admin):
    return [{"id": z.id, "name": z.name, "city": z.city, "center_lat": z.center_lat, "center_lng": z.center_lng, "radius_km": z.radius_km, "active": z.active}
            for z in (await db.scalars(select(Zone).order_by(Zone.id))).all()]


@router.post("/zones", status_code=201)
async def add_zone(body: ZoneIn, db: DB, admin: CatalogEditor):
    z = Zone(**body.model_dump())
    db.add(z)
    await db.flush()
    audit(db, admin, "zone.add", "zone", z.id, name=z.name)
    return {"id": z.id}


@router.patch("/zones/{zid}")
async def patch_zone(zid: int, body: ZonePatch, db: DB, admin: CatalogEditor):
    z = await db.get(Zone, zid)
    if z is None:
        raise not_found("Zone")
    ch = body.model_dump(exclude_none=True)
    for k, v in ch.items():
        setattr(z, k, v)
    audit(db, admin, "zone.update", "zone", zid, **ch)
    return {"ok": True}


# ---------------------------------------------------------------- provider wallet / dues
@router.get("/wallet/dues")
async def dues(db: DB, _: Admin):
    bal = (await db.execute(select(WalletEntry.provider_id, func.sum(WalletEntry.amount_paise)).group_by(WalletEntry.provider_id))).all()
    rows = sorted([(pid, int(b)) for pid, b in bal if b < 0], key=lambda r: r[1])
    names = {u.id: u for u in (await db.scalars(select(User).where(User.id.in_([r[0] for r in rows] or [uuid.uuid4()])))).all()}
    return [{"provider_id": str(pid), "name": names[pid].name, "phone": names[pid].phone, "balance_paise": b} for pid, b in rows if pid in names]


class WalletAdjust(BaseModel):
    amount_paise: int = Field(ge=-5_000_000, le=5_000_000)
    memo: str = Field(min_length=5, max_length=120)


@router.post("/providers/{pid}/wallet", status_code=201)
async def wallet_adjust(pid: uuid.UUID, body: WalletAdjust, db: DB, admin: Finance):
    if body.amount_paise == 0:
        raise bad_request("zero", "Amount cannot be zero")
    p = await db.get(User, pid)
    if p is None or p.role != "provider":
        raise not_found("Provider")
    db.add(WalletEntry(provider_id=pid, amount_paise=body.amount_paise, kind="adjustment", memo=body.memo))
    audit(db, admin, "wallet.adjust", "user", pid, amount_paise=body.amount_paise, memo=body.memo)
    return Response(status_code=201)
