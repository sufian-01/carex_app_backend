from tests.conftest import LAT, LNG, approved_provider, login

ADDR = {"address_line": "Flat 4B, Jamia Nagar, New Delhi", "lat": LAT, "lng": LNG}
BOOK = {"service_slug": "hospital", "hours": 3, **ADDR}
OWNER = "admin@carexhelper.com"


async def owner(client):
    return (await login(client, OWNER, "admin"))[0]


async def add(client, oh, email, role):
    r = await client.post("/v1/admin/admins", headers=oh, json={"email": email, "role": role})
    assert r.status_code == 201, r.text
    return (await login(client, email, "admin"))[0]


async def test_roles_limit_what_each_member_can_do(client):
    ph, pid = await approved_provider(client)
    ch, _ = await login(client, "9876543210", "customer", "Priya")
    b = (await client.post("/v1/customer/bookings", headers=ch, json=BOOK)).json()
    oh = await owner(client)
    ver = await add(client, oh, "verifier@carexhelper.com", "verifier")
    sup = await add(client, oh, "support@carexhelper.com", "support")
    fin = await add(client, oh, "finance@carexhelper.com", "finance")
    mgr = await add(client, oh, "manager@carexhelper.com", "manager")

    # everybody can read the dashboard, people, bookings and the team
    for h in (ver, sup, fin, mgr):
        for path in ("/stats", f"/users/{pid}", "/bookings", "/admins", "/roles"):
            assert (await client.get("/v1/admin" + path, headers=h)).status_code == 200, path
    # logs: owner and manager only
    for h, code in ((ver, 403), (sup, 403), (fin, 403), (mgr, 200), (oh, 200)):
        assert (await client.get("/v1/admin/audit", headers=h)).status_code == code
        assert (await client.get("/v1/admin/security-events", headers=h)).status_code == code
    # KYC documents: verifier, manager, owner. Support and finance never.
    did = (await client.get(f"/v1/admin/users/{pid}", headers=oh)).json()["profile"]["documents"][0]["id"]
    for h, code in ((ver, 200), (mgr, 200), (sup, 403), (fin, 403)):
        assert (await client.get(f"/v1/admin/documents/{did}/file", headers=h)).status_code == code
    # suspend / cancel: support, manager
    assert (await client.post(f"/v1/admin/users/{pid}/suspend", headers=ver, json={"reason": "no reason at all"})).status_code == 403
    assert (await client.post(f"/v1/admin/bookings/{b['id']}/cancel", headers=fin, json={"reason": "not my job"})).status_code == 403
    assert (await client.post(f"/v1/admin/bookings/{b['id']}/cancel", headers=sup, json={"reason": "customer asked us"})).status_code == 200
    # wallet: finance, manager
    adj = {"amount_paise": 100, "memo": "test adjustment"}
    assert (await client.post(f"/v1/admin/providers/{pid}/wallet", headers=sup, json=adj)).status_code == 403
    assert (await client.post(f"/v1/admin/providers/{pid}/wallet", headers=fin, json=adj)).status_code == 201
    # catalog: manager, owner
    sid = (await client.get("/v1/admin/services", headers=oh)).json()[0]["id"]
    assert (await client.patch(f"/v1/admin/services/{sid}", headers=sup, json={"active": True})).status_code == 403
    assert (await client.patch(f"/v1/admin/services/{sid}", headers=mgr, json={"active": True})).status_code == 200
    # team management: owner only, even a manager cannot
    for h in (mgr, sup, ver, fin):
        assert (await client.post("/v1/admin/admins", headers=h, json={"email": "x@carexhelper.com", "role": "support"})).status_code == 403
        assert (await client.post(f"/v1/admin/admins/{pid}/remove", headers=h)).status_code == 403
    me = (await client.get("/v1/admin/me", headers=ver)).json()
    assert me["role"] == "verifier" and "providers.review" in me["permissions"] and "wallet.adjust" not in me["permissions"]
    assert (await client.get("/v1/admin/me", headers=oh)).json()["role"] == "owner"


async def test_owner_changes_roles_and_sees_member_activity(client):
    oh = await owner(client)
    sup = await add(client, oh, "support@carexhelper.com", "support")
    team = (await client.get("/v1/admin/admins", headers=oh)).json()
    sid = next(t["id"] for t in team if t["email"] == "support@carexhelper.com")
    ph, pid = await approved_provider(client)
    await client.post(f"/v1/admin/users/{pid}/suspend", headers=sup, json={"reason": "spam behaviour reported"})
    act = (await client.get(f"/v1/admin/admins/{sid}/activity", headers=oh)).json()
    assert act["totals"] == {"user.suspend": 1} and act["recent"][0]["entity_id"] == pid and any(e["event"] in ("login", "signup") for e in act["sign_ins"])
    mine = (await client.get("/v1/admin/audit", headers=oh, params={"actor_id": sid})).json()
    assert mine["total"] == 1
    assert (await client.get(f"/v1/admin/admins/{sid}/activity", headers=sup)).status_code == 200  # own activity
    assert (await client.patch(f"/v1/admin/admins/{sid}", headers=oh, json={"role": "owner"})).status_code == 400
    assert (await client.patch(f"/v1/admin/admins/{sid}", headers=oh, json={"role": "finance"})).status_code == 200
    assert (await client.post(f"/v1/admin/users/{pid}/unsuspend", headers=sup)).status_code == 403  # role changed, effective immediately
    owner_id = next(t["id"] for t in team if t["is_owner"])
    assert (await client.patch(f"/v1/admin/admins/{owner_id}", headers=oh, json={"role": "support"})).status_code == 409
    assert (await client.post(f"/v1/admin/admins/{owner_id}/remove", headers=oh)).status_code == 409


async def test_password_flow_lockout_reset_and_removal(client):
    oh = await owner(client)
    mh = await add(client, oh, "ops@carexhelper.com", "support")
    pw = {"email": "ops@carexhelper.com", "password": "Sunrise-2026-ok"}
    assert (await client.post("/v1/auth/admin/login", json=pw)).status_code == 401  # no password yet
    assert (await client.post("/v1/admin/me/password", headers=mh, json={"password": "short"})).status_code == 422
    assert (await client.post("/v1/admin/me/password", headers=mh, json={"password": "alllettersonly"})).status_code == 400
    assert (await client.post("/v1/admin/me/password", headers=mh, json={"password": pw["password"]})).status_code == 200
    r = await client.post("/v1/auth/admin/login", json=pw)
    assert r.status_code == 200 and r.json()["user"]["email"] == "ops@carexhelper.com"
    new = {"Authorization": "Bearer " + r.json()["access_token"]}
    assert (await client.get("/v1/admin/me", headers=new)).json()["has_password"] is True
    # changing it needs the current one
    assert (await client.post("/v1/admin/me/password", headers=new, json={"password": "Another-Pass-77"})).status_code == 400
    assert (await client.post("/v1/admin/me/password", headers=new, json={"password": "Another-Pass-77", "current_password": pw["password"]})).status_code == 200
    # five wrong tries lock the account, even for the right password
    for _ in range(5):
        assert (await client.post("/v1/auth/admin/login", json={**pw, "password": "wrong-password-1"})).status_code == 401
    assert (await client.post("/v1/auth/admin/login", json={"email": pw["email"], "password": "Another-Pass-77"})).status_code == 429
    ah = await owner(client)
    assert any(e["event"] == "password_locked" for e in (await client.get("/v1/admin/security-events?event=password_locked", headers=ah)).json()["items"])
    # owner resets the password: old one stops working, emailed code still works
    team = (await client.get("/v1/admin/admins", headers=ah)).json()
    mid = next(t["id"] for t in team if t["email"] == "ops@carexhelper.com")
    assert (await client.post(f"/v1/admin/admins/{mid}/reset-password", headers=ah)).status_code == 200
    assert (await client.post("/v1/auth/admin/login", json={"email": pw["email"], "password": "Another-Pass-77"})).status_code == 401
    mh2, _ = await login(client, "ops@carexhelper.com", "admin")
    assert (await client.get("/v1/admin/me", headers=mh2)).json()["has_password"] is False
    # removal: signed out at once, no code, no password, but the owner can add them back
    await client.post("/v1/admin/me/password", headers=mh2, json={"password": "Brand-New-Pass-1"})
    assert (await client.post(f"/v1/admin/admins/{mid}/remove", headers=ah)).status_code == 200
    assert (await client.get("/v1/admin/me", headers=mh2)).status_code == 401
    assert (await client.post("/v1/auth/admin/login", json={"email": pw["email"], "password": "Brand-New-Pass-1"})).status_code == 401
    await client.post("/v1/auth/otp/request", json={"identifier": "ops@carexhelper.com", "role": "admin"})
    assert (await client.post("/v1/auth/otp/verify", json={"identifier": "ops@carexhelper.com", "role": "admin", "code": "123456"})).status_code == 400  # no code was sent
    removed = next(t for t in (await client.get("/v1/admin/admins", headers=ah)).json() if t["id"] == mid)
    assert removed["is_active"] is False and removed["removed_at"]
    r = await client.post("/v1/admin/admins", headers=ah, json={"email": "ops@carexhelper.com", "role": "verifier"})
    assert r.status_code == 201 and r.json()["restored"] is True
    back, _ = await login(client, "ops@carexhelper.com", "admin")
    me = (await client.get("/v1/admin/me", headers=back)).json()
    assert me["role"] == "verifier" and me["has_password"] is False  # old password is gone for good


async def test_admin_sees_when_a_kyc_file_is_missing(client):
    from app.core.storage import storage

    ph, pid = await approved_provider(client)
    oh = await owner(client)
    d = (await client.get(f"/v1/admin/users/{pid}", headers=oh)).json()
    assert all(d["file_ok"].values()) and len(d["file_ok"]) == 2
    did = d["profile"]["documents"][0]["id"]
    import os

    from app.models import ProviderDocument  # noqa: F401
    docs = d["profile"]["documents"]
    key_path = None
    from sqlalchemy import select

    from app.core.db import SessionLocal
    async with SessionLocal() as db:
        row = (await db.scalars(select(ProviderDocument).where(ProviderDocument.id == __import__("uuid").UUID(did)))).one()
        key_path = storage.root / row.file_key
    os.remove(key_path)  # simulate a wiped disk after a redeploy
    d2 = (await client.get(f"/v1/admin/users/{pid}", headers=oh)).json()
    assert d2["file_ok"][did] is False and len(docs) == 2
    r = await client.get(f"/v1/admin/documents/{did}/file", headers=oh)
    assert r.status_code == 404 and r.json()["error"]["code"] == "file_missing"
