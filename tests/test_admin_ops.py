from tests.conftest import LAT, LNG, approved_provider, login

ADDR = {"address_line": "Flat 4B, Jamia Nagar, New Delhi", "lat": LAT, "lng": LNG}
BOOK = {"service_slug": "hospital", "hours": 3, **ADDR}


async def admin(client):
    h, _ = await login(client, "admin@carexhelper.com", "admin")
    return h


async def test_admin_only_and_me(client):
    ch, _ = await login(client, "9876543210", "customer")
    for path in ("/stats", "/users?role=customer", "/bookings", "/issues", "/audit", "/security-events", "/admins", "/services", "/zones", "/wallet/dues"):
        assert (await client.get("/v1/admin" + path, headers=ch)).status_code == 403, path
        assert (await client.get("/v1/admin" + path)).status_code == 401, path
    me = (await client.get("/v1/admin/me", headers=await admin(client))).json()
    assert me["email"] == "admin@carexhelper.com" and me["is_owner"] is True


async def test_dashboard_and_people_search(client):
    ph, pid = await approved_provider(client, name="Aisha Khan")
    await login(client, "9876543210", "customer", "Priya Singh")
    ah = await admin(client)
    st = (await client.get("/v1/admin/stats", headers=ah)).json()
    assert st["customers"] == 1 and st["providers"] == 1 and st["providers_by_status"]["approved"] == 1 and st["providers_online"] == 1
    cust = (await client.get("/v1/admin/users?role=customer&q=priya", headers=ah)).json()
    assert cust["total"] == 1 and cust["items"][0]["name"] == "Priya Singh"
    assert (await client.get("/v1/admin/users?role=customer&q=9876543210", headers=ah)).json()["total"] == 1
    assert (await client.get("/v1/admin/users?role=customer&q=nobody", headers=ah)).json()["total"] == 0
    prov = (await client.get("/v1/admin/users?role=provider&review=approved", headers=ah)).json()
    assert prov["items"][0]["id"] == pid and prov["items"][0]["is_online"] is True
    d = (await client.get(f"/v1/admin/users/{pid}", headers=ah)).json()
    assert d["profile"]["review_status"] == "approved" and len(d["profile"]["documents"]) == 2 and d["wallet_balance_paise"] == 0
    assert any(e["event"] in ("signup", "login") for e in d["auth_events"])


async def test_suspend_blocks_login_tokens_and_dispatch(client):
    ph, pid = await approved_provider(client)
    _, prov_tokens = await login(client, "9111111111", "provider")
    ah = await admin(client)
    r = await client.post(f"/v1/admin/users/{pid}/suspend", headers=ah, json={"reason": "policy violation"})
    assert r.status_code == 200
    assert (await client.get("/v1/provider/profile", headers=ph)).status_code == 401  # access token dead immediately
    assert (await client.post("/v1/auth/refresh", json={"refresh_token": prov_tokens["refresh_token"]})).status_code == 401
    await client.post("/v1/auth/otp/request", json={"identifier": "9111111111", "role": "provider"})
    r = await client.post("/v1/auth/otp/verify", json={"identifier": "9111111111", "role": "provider", "code": "123456"})
    assert r.status_code == 403 and "suspended" in r.json()["error"]["message"]
    ch, _ = await login(client, "9876543210", "customer")
    assert (await client.post("/v1/customer/bookings", headers=ch, json=BOOK)).json()["status"] == "no_provider"  # not offered work
    ev = (await client.get("/v1/admin/security-events?event=blocked_suspended", headers=ah)).json()
    assert ev["total"] == 1 and "•" in ev["items"][0]["identifier"]
    assert (await client.post(f"/v1/admin/users/{pid}/unsuspend", headers=ah)).status_code == 200
    await login(client, "9111111111", "provider")  # can sign in again
    actions = [a["action"] for a in (await client.get("/v1/admin/audit", headers=ah)).json()["items"]]
    assert "user.suspend" in actions and "user.unsuspend" in actions


async def test_issue_lifecycle_with_audit(client):
    ph, pid = await approved_provider(client)
    ch, _ = await login(client, "9876543210", "customer", "Priya")
    b = (await client.post("/v1/customer/bookings", headers=ch, json=BOOK)).json()
    # validation + ownership
    assert (await client.post("/v1/support/issues", headers=ch, json={"category": "safety", "description": "short"})).status_code == 422
    other, _ = await login(client, "9123456789", "customer")
    assert (await client.post("/v1/support/issues", headers=other, json={"category": "safety", "description": "this is long enough", "booking_id": b["id"]})).status_code == 404
    r = await client.post("/v1/support/issues", headers=ch, json={"category": "misconduct", "description": "Provider was rude and asked for extra cash", "booking_id": b["id"]})
    assert r.status_code == 201
    iid = r.json()["id"]
    ah = await admin(client)
    lst = (await client.get("/v1/admin/issues?status=active", headers=ah)).json()
    assert lst["total"] == 1 and lst["items"][0]["against_id"] is None  # provider has not accepted yet
    assert (await client.patch(f"/v1/admin/issues/{iid}", headers=ah, json={"status": "resolved"})).status_code == 400  # needs a resolution message
    assert (await client.patch(f"/v1/admin/issues/{iid}", headers=ah, json={"status": "resolved", "resolution": "Warned the provider", "admin_note": "internal"})).status_code == 200
    mine = (await client.get("/v1/support/issues", headers=ch)).json()
    assert mine[0]["status"] == "resolved" and mine[0]["resolution"] == "Warned the provider" and "admin_note" not in mine[0]
    assert (await client.get(f"/v1/admin/issues/{iid}", headers=ah)).json()["admin_note"] == "internal"
    assert "issue.update" in [a["action"] for a in (await client.get("/v1/admin/audit?action=issue", headers=ah)).json()["items"]]
    notes = (await client.get("/v1/notifications", headers=ch)).json()
    assert any(n["kind"] == "issue.update" for n in notes)
    # a provider can report the customer too
    await client.post(f"/v1/customer/bookings/{b['id']}/cancel", headers=ch, json={})


async def test_admin_cancel_booking_and_booking_views(client):
    ph, _ = await approved_provider(client)
    ch, _ = await login(client, "9876543210", "customer", "Priya")
    b = (await client.post("/v1/customer/bookings", headers=ch, json=BOOK)).json()
    oid = (await client.get("/v1/provider/offers", headers=ph)).json()[0]["id"]
    await client.post(f"/v1/provider/offers/{oid}/accept", headers=ph)
    await client.post(f"/v1/customer/bookings/{b['id']}/pay", headers=ch, json={"mode": "online"})
    ah = await admin(client)
    lst = (await client.get("/v1/admin/bookings?status=confirmed&q=priya", headers=ah)).json()
    assert lst["total"] == 1 and lst["items"][0]["customer"] == "Priya"
    d = (await client.get(f"/v1/admin/bookings/{b['id']}", headers=ah)).json()
    assert d["payments"][0]["status"] == "paid" and d["offers"][0]["status"] == "accepted" and d["customer"]["phone"]
    assert (await client.post(f"/v1/admin/bookings/{b['id']}/cancel", headers=ah, json={"reason": "x"})).status_code == 422  # reason too short
    assert (await client.post(f"/v1/admin/bookings/{b['id']}/cancel", headers=ah, json={"reason": "Provider unreachable"})).status_code == 200
    d = (await client.get(f"/v1/admin/bookings/{b['id']}", headers=ah)).json()
    assert d["status"] == "cancelled" and d["cancelled_by"] == "admin" and d["payments"][0]["status"] == "refunded"
    assert (await client.get(f"/v1/customer/bookings/{b['id']}", headers=ch)).json()["status"] == "cancelled"


async def test_team_catalog_and_wallet(client):
    ah = await admin(client)
    # owner adds a teammate, who cannot add others
    assert (await client.post("/v1/admin/admins", headers=ah, json={"email": "ops@carexhelper.com"})).status_code == 201
    assert (await client.post("/v1/admin/admins", headers=ah, json={"email": "ops@carexhelper.com"})).status_code == 409
    oh, _ = await login(client, "ops@carexhelper.com", "admin")
    assert (await client.post("/v1/admin/admins", headers=oh, json={"email": "x@carexhelper.com"})).status_code == 403
    team = (await client.get("/v1/admin/admins", headers=oh)).json()
    assert {t["email"] for t in team} == {"admin@carexhelper.com", "ops@carexhelper.com"}
    ops_id = next(t["id"] for t in team if t["email"] == "ops@carexhelper.com")
    owner_id = next(t["id"] for t in team if t["is_owner"])
    assert (await client.post(f"/v1/admin/admins/{owner_id}/disable", headers=ah)).status_code == 409
    assert (await client.post(f"/v1/admin/admins/{ops_id}/disable", headers=ah)).status_code == 200
    assert (await client.get("/v1/admin/me", headers=oh)).status_code == 401
    # catalog
    svcs = (await client.get("/v1/admin/services", headers=ah)).json()
    sid = svcs[0]["id"]
    assert (await client.patch(f"/v1/admin/services/{sid}", headers=ah, json={"suggested_rate_paise": 40000, "active": False})).status_code == 200
    assert not any(s["slug"] == svcs[0]["slug"] for s in (await client.get(f"/v1/catalog/services?lat={LAT}&lng={LNG}")).json()["services"])
    assert (await client.patch(f"/v1/admin/services/{sid}", headers=ah, json={"suggested_rate_paise": 10})).status_code == 422
    z = (await client.post("/v1/admin/zones", headers=ah, json={"name": "Noida", "city": "Noida", "center_lat": 28.57, "center_lng": 77.32, "radius_km": 10})).json()
    assert (await client.patch(f"/v1/admin/zones/{z['id']}", headers=ah, json={"radius_km": 12})).status_code == 200
    # wallet dues
    await client.patch(f"/v1/admin/services/{sid}", headers=ah, json={"active": True})
    ph, pid = await approved_provider(client)
    ch, _ = await login(client, "9876543210", "customer")
    b = (await client.post("/v1/customer/bookings", headers=ch, json=BOOK)).json()
    oid = (await client.get("/v1/provider/offers", headers=ph)).json()[0]["id"]
    await client.post(f"/v1/provider/offers/{oid}/accept", headers=ph)
    paid = (await client.post(f"/v1/customer/bookings/{b['id']}/pay", headers=ch, json={"mode": "cash"})).json()
    await client.post(f"/v1/provider/bookings/{b['id']}/start", headers=ph, json={"code": paid["start_code"]})
    await client.post(f"/v1/provider/bookings/{b['id']}/complete", headers=ph)
    dues = (await client.get("/v1/admin/wallet/dues", headers=ah)).json()
    assert len(dues) == 1 and dues[0]["balance_paise"] < 0
    owed = -dues[0]["balance_paise"]
    assert (await client.post(f"/v1/admin/providers/{pid}/wallet", headers=ah, json={"amount_paise": owed, "memo": "Cash received at office"})).status_code == 201
    assert (await client.get("/v1/admin/wallet/dues", headers=ah)).json() == []
    st = (await client.get("/v1/admin/stats", headers=ah)).json()
    assert st["completed_value_paise"] > 0 and st["providers_owing"] == 0
    acts = {a["action"] for a in (await client.get("/v1/admin/audit?limit=200", headers=ah)).json()["items"]}
    assert {"admin.add", "admin.disable", "service.update", "zone.add", "wallet.adjust"} <= acts
