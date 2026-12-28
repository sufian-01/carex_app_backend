from datetime import timedelta

from sqlalchemy import update

from app.core.db import SessionLocal, utcnow
from app.models import BookingOffer
from tests.conftest import LAT, LNG, approved_provider, login

ADDR = {"address_line": "Flat 4B, Abul Fazal Enclave, Jamia Nagar", "lat": LAT, "lng": LNG}


def book(**kw):
    return {"service_slug": "hospital", "hours": 3, **ADDR, **kw}


async def test_happy_path_online_payment_and_settlement(client):
    ph, pid = await approved_provider(client)
    ch, _ = await login(client, "9876543210", "customer", "Priya")

    # discovery
    cat = (await client.get(f"/v1/catalog/services?lat={LAT}&lng={LNG}")).json()
    assert cat["serviceable"] and next(s for s in cat["services"] if s["slug"] == "hospital")["providers_online"] == 1
    lst = (await client.get(f"/v1/customer/providers?service=hospital&lat={LAT}&lng={LNG}", headers=ch)).json()
    assert len(lst) == 1 and lst[0]["id"] == pid and lst[0]["rate_paise"] == 40000

    # request -> offer to provider
    b = (await client.post("/v1/customer/bookings", headers=ch, json=book(provider_id=pid))).json()
    assert b["status"] == "requested" and b["price_paise"] == 120000 and b["fee_paise"] == 3000 and b["total_paise"] == 123000
    offers = (await client.get("/v1/provider/offers", headers=ph)).json()
    assert len(offers) == 1 and offers[0]["earn_paise"] == 120000 - 24000
    assert "Abul" not in str(offers[0])  # exact address hidden until accept

    # accept -> pay -> start -> complete
    acc = (await client.post(f"/v1/provider/offers/{offers[0]['id']}/accept", headers=ph)).json()
    assert acc["status"] == "accepted" and acc["address_line"].startswith("Flat 4B")
    assert (await client.get(f"/v1/customer/bookings/{b['id']}", headers=ch)).json()["start_code"] is None
    paid = (await client.post(f"/v1/customer/bookings/{b['id']}/pay", headers=ch, json={"mode": "online"})).json()
    assert paid["status"] == "confirmed" and paid["start_code"] and paid["provider"]["phone"]
    code = paid["start_code"]
    bad = await client.post(f"/v1/provider/bookings/{b['id']}/start", headers=ph, json={"code": "0000" if code != "0000" else "1111"})
    assert bad.status_code == 400
    assert (await client.post(f"/v1/provider/bookings/{b['id']}/start", headers=ph, json={"code": code})).json()["status"] == "in_progress"
    done = (await client.post(f"/v1/provider/bookings/{b['id']}/complete", headers=ph)).json()
    assert done["status"] == "completed"
    assert (await client.post(f"/v1/provider/bookings/{b['id']}/complete", headers=ph)).status_code == 409  # no double settlement

    earn = (await client.get("/v1/provider/earnings", headers=ph)).json()
    assert earn["balance_paise"] == 120000 - 24000 and earn["jobs_done"] == 1

    # review updates rating once
    assert (await client.post(f"/v1/customer/bookings/{b['id']}/review", headers=ch, json={"rating": 5, "text": "Great"})).status_code == 201
    assert (await client.post(f"/v1/customer/bookings/{b['id']}/review", headers=ch, json={"rating": 1})).status_code == 409
    prof = (await client.get("/v1/provider/profile", headers=ph)).json()
    assert prof["rating_avg"] == 5.0 and prof["rating_count"] == 1


async def test_cash_booking_creates_commission_due(client):
    ph, pid = await approved_provider(client)
    ch, _ = await login(client, "9876543210", "customer")
    b = (await client.post("/v1/customer/bookings", headers=ch, json=book())).json()  # auto-match: suggested rate 30000
    assert b["price_paise"] == 90000
    oid = (await client.get("/v1/provider/offers", headers=ph)).json()[0]["id"]
    await client.post(f"/v1/provider/offers/{oid}/accept", headers=ph)
    paid = (await client.post(f"/v1/customer/bookings/{b['id']}/pay", headers=ch, json={"mode": "cash"})).json()
    await client.post(f"/v1/provider/bookings/{b['id']}/start", headers=ph, json={"code": paid["start_code"]})
    await client.post(f"/v1/provider/bookings/{b['id']}/complete", headers=ph)
    # provider owes fee(3000) + commission(18000) - lock(10000) = 11000
    assert (await client.get("/v1/provider/earnings", headers=ph)).json()["balance_paise"] == -11000


async def test_first_accept_wins_and_others_get_taken(client):
    p1, _ = await approved_provider(client, "9111111111", "One")
    p2, _ = await approved_provider(client, "9222222222", "Two", lat=LAT + 0.01)
    ch, _ = await login(client, "9876543210", "customer")
    await client.post("/v1/customer/bookings", headers=ch, json=book())
    o1 = (await client.get("/v1/provider/offers", headers=p1)).json()[0]["id"]
    o2 = (await client.get("/v1/provider/offers", headers=p2)).json()[0]["id"]
    assert (await client.post(f"/v1/provider/offers/{o1}/accept", headers=p1)).status_code == 200
    r = await client.post(f"/v1/provider/offers/{o2}/accept", headers=p2)
    assert r.status_code == 409
    assert (await client.get("/v1/provider/offers", headers=p2)).json() == []


async def test_busy_provider_not_offered_new_request(client):
    ph, _ = await approved_provider(client)
    c1, _ = await login(client, "9876543210", "customer")
    c2, _ = await login(client, "9123456789", "customer")
    await client.post("/v1/customer/bookings", headers=c1, json=book())
    oid = (await client.get("/v1/provider/offers", headers=ph)).json()[0]["id"]
    await client.post(f"/v1/provider/offers/{oid}/accept", headers=ph)
    r = await client.post("/v1/customer/bookings", headers=c2, json=book())
    assert r.json()["status"] == "no_provider"


async def test_expired_offer_becomes_no_provider(client):
    ph, _ = await approved_provider(client)
    ch, _ = await login(client, "9876543210", "customer")
    b = (await client.post("/v1/customer/bookings", headers=ch, json=book())).json()
    async with SessionLocal() as db:
        await db.execute(update(BookingOffer).values(expires_at=utcnow() - timedelta(seconds=1)))
        await db.commit()
    assert (await client.get(f"/v1/customer/bookings/{b['id']}", headers=ch)).json()["status"] == "no_provider"
    oid = None
    assert (await client.get("/v1/provider/offers", headers=ph)).json() == [] and oid is None


async def test_not_serviceable_and_validation(client):
    await approved_provider(client)
    ch, _ = await login(client, "9876543210", "customer")
    r = await client.post("/v1/customer/bookings", headers=ch, json=book(lat=19.07, lng=72.87))
    assert r.status_code == 422 and r.json()["error"]["code"] == "not_serviceable"
    assert (await client.post("/v1/customer/bookings", headers=ch, json=book(hours=1))).status_code == 400  # below min hours
    assert (await client.post("/v1/customer/bookings", headers=ch, json={"service_slug": "hospital", "hours": 3})).status_code == 400
    assert (await client.get("/v1/catalog/services?lat=19.07&lng=72.87")).json()["serviceable"] is False


async def test_cancel_refunds_and_blocks_others(client):
    ph, _ = await approved_provider(client)
    ch, _ = await login(client, "9876543210", "customer")
    other, _ = await login(client, "9123456789", "customer")
    b = (await client.post("/v1/customer/bookings", headers=ch, json=book())).json()
    assert (await client.get(f"/v1/customer/bookings/{b['id']}", headers=other)).status_code == 404
    oid = (await client.get("/v1/provider/offers", headers=ph)).json()[0]["id"]
    await client.post(f"/v1/provider/offers/{oid}/accept", headers=ph)
    await client.post(f"/v1/customer/bookings/{b['id']}/pay", headers=ch, json={"mode": "online"})
    r = await client.post(f"/v1/customer/bookings/{b['id']}/cancel", headers=ch, json={"reason": "plans changed"})
    assert r.json()["status"] == "cancelled"
    assert (await client.post(f"/v1/customer/bookings/{b['id']}/cancel", headers=ch, json={})).status_code == 409
    assert (await client.get("/v1/provider/earnings", headers=ph)).json()["balance_paise"] == 0


async def test_start_code_locks_after_five_wrong_tries(client):
    ph, _ = await approved_provider(client)
    ch, _ = await login(client, "9876543210", "customer")
    b = (await client.post("/v1/customer/bookings", headers=ch, json=book())).json()
    oid = (await client.get("/v1/provider/offers", headers=ph)).json()[0]["id"]
    await client.post(f"/v1/provider/offers/{oid}/accept", headers=ph)
    paid = (await client.post(f"/v1/customer/bookings/{b['id']}/pay", headers=ch, json={"mode": "online"})).json()
    wrong = "0000" if paid["start_code"] != "0000" else "1111"
    for _ in range(5):
        assert (await client.post(f"/v1/provider/bookings/{b['id']}/start", headers=ph, json={"code": wrong})).status_code == 400
    r = await client.post(f"/v1/provider/bookings/{b['id']}/start", headers=ph, json={"code": paid["start_code"]})
    assert r.status_code == 429


async def test_without_gateway_online_is_blocked_and_cash_has_no_lock(client, monkeypatch):
    from app.core import config
    monkeypatch.setattr(config.settings, "online_payments", False)
    ph, _ = await approved_provider(client)
    ch, _ = await login(client, "9876543210", "customer")
    b = (await client.post("/v1/customer/bookings", headers=ch, json=book())).json()
    oid = (await client.get("/v1/provider/offers", headers=ph)).json()[0]["id"]
    await client.post(f"/v1/provider/offers/{oid}/accept", headers=ph)
    r = await client.post(f"/v1/customer/bookings/{b['id']}/pay", headers=ch, json={"mode": "online"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "online_unavailable"
    paid = (await client.post(f"/v1/customer/bookings/{b['id']}/pay", headers=ch, json={"mode": "cash"})).json()
    assert paid["status"] == "confirmed" and paid["cash_lock_paise"] == 0
    await client.post(f"/v1/provider/bookings/{b['id']}/start", headers=ph, json={"code": paid["start_code"]})
    await client.post(f"/v1/provider/bookings/{b['id']}/complete", headers=ph)
    # no lock was held, so provider owes the full fee + commission (3000 + 18000)
    assert (await client.get("/v1/provider/earnings", headers=ph)).json()["balance_paise"] == -21000


async def test_cancelled_request_disappears_from_provider_offers(client):
    ph, _ = await approved_provider(client)
    ch, _ = await login(client, "9876543210", "customer")
    b = (await client.post("/v1/customer/bookings", headers=ch, json=book())).json()
    assert len((await client.get("/v1/provider/offers", headers=ph)).json()) == 1
    assert (await client.post(f"/v1/customer/bookings/{b['id']}/cancel", headers=ch, json={})).json()["status"] == "cancelled"
    assert (await client.get("/v1/provider/offers", headers=ph)).json() == []


async def test_sos_reaches_the_admin_console(client):
    ph, _ = await approved_provider(client)
    ch, _ = await login(client, "9876543210", "customer", "Priya")
    b = (await client.post("/v1/customer/bookings", headers=ch, json=book())).json()
    assert (await client.post(f"/v1/customer/bookings/{b['id']}/sos", headers=ch)).status_code == 201
    ah, _ = await login(client, "admin@carexhelper.com", "admin")
    tickets = (await client.get("/v1/admin/sos", headers=ah)).json()
    assert len(tickets) == 1 and tickets[0]["user_name"] == "Priya" and "Jamia Nagar" in tickets[0]["address"]
    assert (await client.get("/v1/admin/sos", headers=ch)).status_code == 403
    assert (await client.post(f"/v1/admin/sos/{tickets[0]['id']}/resolve", headers=ah)).status_code == 204
    assert (await client.get("/v1/admin/sos", headers=ah)).json() == []
