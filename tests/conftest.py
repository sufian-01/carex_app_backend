import os
import tempfile

os.environ.update(ENV="test", DATABASE_URL="sqlite+aiosqlite://", DEV_FIXED_OTP="123456",
                  JWT_SECRET="test-secret-test-secret-test-secret-123", MEDIA_DIR=tempfile.mkdtemp(),
                  OTP_RESEND_GAP_SEC="0", OTP_DAILY_LIMIT="1000")

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402

from app.core.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import User  # noqa: E402
from app.scripts.seed import main as seed  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
OTP = "123456"
LAT, LNG = 28.5616, 77.2857  # Jamia Nagar, inside the seeded zone


@pytest_asyncio.fixture(autouse=True)
async def fresh_db():
    async with engine.begin() as c:
        await c.run_sync(Base.metadata.drop_all)
        await c.run_sync(Base.metadata.create_all)
    await seed(demo=False)
    async with SessionLocal() as db:
        db.add(User(role="admin", email="admin@carexhelper.com", name="Admin"))
        await db.commit()
    yield


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def login(client, identifier, role, name=None):
    r = await client.post("/v1/auth/otp/request", json={"identifier": identifier, "role": role})
    assert r.status_code == 204, r.text
    r = await client.post("/v1/auth/otp/verify", json={"identifier": identifier, "role": role, "code": OTP, "name": name})
    assert r.status_code == 200, r.text
    d = r.json()
    return {"Authorization": f"Bearer {d['access_token']}"}, d


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: slow test")


@pytest.fixture
def png():
    return PNG


async def approved_provider(client, phone="9111111111", name="Test Provider", lat=LAT, lng=LNG, rate=40000, slug="hospital"):
    """Full onboarding + admin approval + go online. Returns (headers, provider_id)."""
    h, d = await login(client, phone, "provider", name)
    pid = d["user"]["id"]
    assert (await client.put("/v1/provider/profile", headers=h, json={"name": name, "years_exp": 5, "languages": "Hindi"})).status_code == 200
    assert (await client.put("/v1/provider/services", headers=h, json=[{"service_slug": slug, "rate_paise": rate}])).status_code == 200
    assert (await client.post("/v1/me/photo", headers=h, files={"file": ("p.png", PNG, "image/png")})).status_code == 200
    for t in ("govt_id", "address_proof"):
        assert (await client.post("/v1/provider/documents", headers=h, data={"doc_type": t}, files={"file": ("d.png", PNG, "image/png")})).status_code == 201
    assert (await client.post("/v1/provider/submit-review", headers=h)).status_code == 200
    ah, _ = await login(client, "admin@carexhelper.com", "admin")
    assert (await client.post(f"/v1/admin/providers/{pid}/approve", headers=ah)).status_code == 200
    assert (await client.post("/v1/provider/online", headers=h, json={"online": True, "lat": lat, "lng": lng})).status_code == 200
    return h, pid
