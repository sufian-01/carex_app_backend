from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import DB
from app.core.geo import haversine_km
from app.models import ProviderProfile, ProviderService, Service, Zone

router = APIRouter(prefix="/catalog", tags=["catalog"])


class ServiceOut(BaseModel):
    id: int
    slug: str
    name: str
    description: str
    suggested_rate_paise: int
    min_hours: int
    providers_online: int = 0


class AvailabilityOut(BaseModel):
    serviceable: bool
    zone: str | None
    services: list[ServiceOut]


async def zone_for(db: AsyncSession, lat: float, lng: float) -> Zone | None:
    zones = (await db.scalars(select(Zone).where(Zone.active.is_(True)))).all()
    for z in zones:
        if haversine_km(lat, lng, z.center_lat, z.center_lng) <= z.radius_km:
            return z
    return None


@router.get("/config")
async def public_config():
    """Numbers the apps need to show price previews. The server stays the source of truth at booking time."""
    from app.core.config import settings
    return {"platform_fee_paise": settings.platform_fee_paise, "cash_lock_paise": settings.cash_lock_paise,
            "online_payments": settings.online_payments, "offer_ttl_sec": settings.offer_ttl_sec, "free_cancel_sec": settings.cancel_free_window_sec}


@router.get("/services", response_model=AvailabilityOut)
async def services(db: DB, lat: float | None = Query(default=None, ge=-90, le=90), lng: float | None = Query(default=None, ge=-180, le=180)):
    """Services visible to a customer. With lat/lng: only if the point is inside an active zone, with live provider counts."""
    zone = None
    if lat is not None and lng is not None:
        zone = await zone_for(db, lat, lng)
    svcs = (await db.scalars(select(Service).where(Service.active.is_(True)).order_by(Service.id))).all()
    if lat is not None and zone is None:
        return AvailabilityOut(serviceable=False, zone=None, services=[])
    counts: dict[int, int] = {}
    if zone:
        rows = await db.execute(
            select(ProviderService.service_id, ProviderProfile.lat, ProviderProfile.lng)
            .join(ProviderProfile, ProviderProfile.user_id == ProviderService.provider_id)
            .where(ProviderProfile.is_online.is_(True), ProviderProfile.review_status == "approved"))
        for sid, plat, plng in rows:
            if plat is not None and haversine_km(lat, lng, plat, plng) <= 10:
                counts[sid] = counts.get(sid, 0) + 1
    out = [ServiceOut(id=s.id, slug=s.slug, name=s.name, description=s.description,
                      suggested_rate_paise=s.suggested_rate_paise, min_hours=s.min_hours,
                      providers_online=counts.get(s.id, 0)) for s in svcs]
    return AvailabilityOut(serviceable=True, zone=zone.name if zone else None, services=out)
