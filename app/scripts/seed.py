"""Seed reference data (idempotent). Usage: python -m app.scripts.seed [--demo]
--demo also creates approved demo providers around Jamia Nagar and an admin (ADMIN_EMAIL)."""
import asyncio
import sys

from sqlalchemy import select

from app.core.config import settings
from app.core.db import SessionLocal, utcnow
from app.models import ProviderProfile, ProviderService, Service, User, Zone

SERVICES = [
    ("hospital", "Hospital companion", "Escort, queues, tests, pharmacy", 30000, 2),
    ("elder", "Elder care at home", "Day or night attendant", 28000, 2),
    ("post-surgery", "Post-surgery support", "Recovery and dressing help", 35000, 2),
    ("companion", "Daily companionship", "Walks, talk, errands", 25000, 2),
]
ZONE = ("South Delhi", "New Delhi", 28.5616, 77.2857, 25.0)
DEMO = [  # name, phone, services(slug->rate), years, lat, lng
    ("Aisha Khan", "9000000001", {"hospital": 35000, "elder": 33000}, 6, 28.5630, 77.2890),
    ("Rahul Sharma", "9000000002", {"hospital": 30000, "companion": 26000}, 4, 28.5700, 77.2950),
    ("Meena Devi", "9000000003", {"elder": 28000, "post-surgery": 34000, "hospital": 28000}, 9, 28.5500, 77.2700),
    ("Farah Ali", "9000000004", {"companion": 32000, "elder": 30000}, 3, 28.5800, 77.3000),
    ("Neeraj Kumar", "9000000005", {"post-surgery": 36000, "hospital": 34000}, 5, 28.5450, 77.2600),
]


async def main(demo: bool) -> None:
    async with SessionLocal() as db:
        for slug, name, desc, rate, mh in SERVICES:
            if not await db.scalar(select(Service.id).where(Service.slug == slug)):
                db.add(Service(slug=slug, name=name, description=desc, suggested_rate_paise=rate, min_hours=mh))
        if not await db.scalar(select(Zone.id).where(Zone.name == ZONE[0])):
            db.add(Zone(name=ZONE[0], city=ZONE[1], center_lat=ZONE[2], center_lng=ZONE[3], radius_km=ZONE[4]))
        await db.flush()
        if settings.admin_email and not await db.scalar(select(User.id).where(User.role == "admin", User.email == settings.admin_email.lower())):
            db.add(User(role="admin", email=settings.admin_email.lower(), name="CareX Admin"))  # ADMIN_EMAIL => admin exists after every deploy
        if demo:
            slugs = {s.slug: s.id for s in (await db.scalars(select(Service))).all()}
            for name, phone, rates, yrs, lat, lng in DEMO:
                if await db.scalar(select(User.id).where(User.role == "provider", User.phone == "91" + phone)):
                    continue
                u = User(role="provider", phone="91" + phone, name=name)
                db.add(u)
                await db.flush()
                db.add(ProviderProfile(user_id=u.id, years_exp=yrs, languages="Hindi, English", bio="Verified CareX provider.",
                                       review_status="approved", approved_at=utcnow(), is_online=True, lat=lat, lng=lng,
                                       loc_updated_at=utcnow(), rating_avg=4.7, rating_count=20))
                for slug, rate in rates.items():
                    db.add(ProviderService(provider_id=u.id, service_id=slugs[slug], rate_paise=rate))
        await db.commit()
    print("seeded", "(with demo data)" if demo else "")


if __name__ == "__main__":
    asyncio.run(main("--demo" in sys.argv))
