from tests.conftest import OTP, login

OWNER = "admin@carexhelper.com"


async def start(client, email, forgot=False):
    r = await client.post("/v1/auth/admin/start", json={"email": email, "forgot": forgot})
    assert r.status_code == 200, r.text
    return r.json()["step"]


async def set_pw(client, email, password, code=OTP):
    return await client.post("/v1/auth/admin/set-password", json={"email": email, "code": code, "password": password})


async def test_first_login_then_password_then_forgot(client):
    # first time: no password yet -> code step, then code + new password signs in
    assert await start(client, OWNER) == "code"
    assert (await set_pw(client, OWNER, "short1")).status_code == 422                  # too short (validation)
    assert (await set_pw(client, OWNER, "onlylettersnodigits")).status_code == 400     # weak, and the code is NOT burned
    assert (await set_pw(client, OWNER, "Wrong-Code-1", code="000000")).status_code == 400
    r = await set_pw(client, OWNER, "First-Password-1")
    assert r.status_code == 200 and r.json()["user"]["email"] == OWNER
    h = {"Authorization": "Bearer " + r.json()["access_token"]}
    assert (await client.get("/v1/admin/me", headers=h)).json()["has_password"] is True
    # every later sign-in: password step
    assert await start(client, OWNER) == "password"
    assert (await client.post("/v1/auth/admin/login", json={"email": OWNER, "password": "First-Password-1"})).status_code == 200
    # forgot: code step again, new password replaces the old one, old sessions end
    old = (await client.post("/v1/auth/admin/login", json={"email": OWNER, "password": "First-Password-1"})).json()
    assert await start(client, OWNER, forgot=True) == "code"
    assert (await set_pw(client, OWNER, "Second-Password-2")).status_code == 200
    assert (await client.post("/v1/auth/refresh", json={"refresh_token": old["refresh_token"]})).status_code == 401
    assert (await client.post("/v1/auth/admin/login", json={"email": OWNER, "password": "First-Password-1"})).status_code == 401
    assert (await client.post("/v1/auth/admin/login", json={"email": OWNER, "password": "Second-Password-2"})).status_code == 200
    ev = {e["event"] for e in (await client.get("/v1/admin/security-events", headers=h)).json()["items"]}
    assert {"password_create", "password_reset", "password_login"} <= ev
    acts = [a["action"] for a in (await client.get("/v1/admin/audit?action=admin.password", headers=h)).json()["items"]]
    assert "admin.password_create" in acts and "admin.password_reset" in acts


async def test_only_approved_team_members_can_get_in(client):
    # an email the owner never approved: same screen, but no code is ever sent and nothing works
    assert await start(client, "stranger@example.com") == "code"
    assert (await set_pw(client, "stranger@example.com", "Stranger-Pass-1")).status_code == 400
    oh, _ = await login(client, OWNER, "admin")
    assert (await client.post("/v1/admin/admins", headers=oh, json={"email": "ops@carexhelper.com", "role": "support"})).status_code == 201
    assert await start(client, "ops@carexhelper.com") == "code"
    r = await set_pw(client, "ops@carexhelper.com", "Ops-Password-1")
    assert r.status_code == 200
    ops = {"Authorization": "Bearer " + r.json()["access_token"]}
    assert (await client.get("/v1/admin/me", headers=ops)).json()["role"] == "support"
    # removing access ends everything, including the forgot-password route
    team = (await client.get("/v1/admin/admins", headers=oh)).json()
    oid = next(t["id"] for t in team if t["email"] == "ops@carexhelper.com")
    assert (await client.post(f"/v1/admin/admins/{oid}/remove", headers=oh)).status_code == 200
    assert (await client.get("/v1/admin/me", headers=ops)).status_code == 401
    assert await start(client, "ops@carexhelper.com", forgot=True) == "code"
    assert (await set_pw(client, "ops@carexhelper.com", "Ops-Password-2")).status_code == 400
    assert (await client.post("/v1/auth/admin/login", json={"email": "ops@carexhelper.com", "password": "Ops-Password-1"})).status_code == 401


async def test_owner_reset_sends_member_back_to_code_step(client):
    oh, _ = await login(client, OWNER, "admin")
    await client.post("/v1/admin/admins", headers=oh, json={"email": "ops@carexhelper.com", "role": "verifier"})
    assert await start(client, "ops@carexhelper.com") == "code"
    assert (await set_pw(client, "ops@carexhelper.com", "Ops-Password-1")).status_code == 200
    assert await start(client, "ops@carexhelper.com") == "password"
    mid = next(t["id"] for t in (await client.get("/v1/admin/admins", headers=oh)).json() if t["email"] == "ops@carexhelper.com")
    await client.post(f"/v1/admin/admins/{mid}/reset-password", headers=oh)
    assert await start(client, "ops@carexhelper.com") == "code"


async def test_phone_is_rejected_for_team_sign_in(client):
    r = await client.post("/v1/auth/admin/start", json={"email": "9876543210"})
    assert r.status_code == 400
