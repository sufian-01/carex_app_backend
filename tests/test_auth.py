from tests.conftest import OTP, PNG, login


async def test_login_with_phone_and_email_same_flow(client):
    h, d = await login(client, "98765 43210", "customer", "Priya")
    assert d["is_new"] and d["user"]["phone"] == "919876543210" and d["user"]["name"] == "Priya"
    h2, d2 = await login(client, "Priya@Example.com", "customer")
    assert d2["user"]["email"] == "priya@example.com"  # separate account until linked


async def test_wrong_otp_and_lockout(client):
    await client.post("/v1/auth/otp/request", json={"identifier": "9876543210", "role": "customer"})
    for _ in range(5):
        r = await client.post("/v1/auth/otp/verify", json={"identifier": "9876543210", "role": "customer", "code": "000000"})
        assert r.status_code == 400
    r = await client.post("/v1/auth/otp/verify", json={"identifier": "9876543210", "role": "customer", "code": OTP})
    assert r.status_code == 429 and r.json()["error"]["code"] == "otp_locked"


async def test_invalid_identifiers(client):
    for bad in ("12345", "abc", "not-an-email@", "5876543210"):
        r = await client.post("/v1/auth/otp/request", json={"identifier": bad, "role": "customer"})
        assert r.status_code in (400, 422), bad


async def test_otp_is_single_use(client):
    await client.post("/v1/auth/otp/request", json={"identifier": "9876543210", "role": "customer"})
    body = {"identifier": "9876543210", "role": "customer", "code": OTP}
    assert (await client.post("/v1/auth/otp/verify", json=body)).status_code == 200
    assert (await client.post("/v1/auth/otp/verify", json=body)).status_code == 400


async def test_refresh_rotation_and_logout(client):
    _, d = await login(client, "9876543210", "customer")
    r = await client.post("/v1/auth/refresh", json={"refresh_token": d["refresh_token"]})
    assert r.status_code == 200
    assert (await client.post("/v1/auth/refresh", json={"refresh_token": d["refresh_token"]})).status_code == 401  # reuse
    new = r.json()["refresh_token"]
    await client.post("/v1/auth/logout", json={"refresh_token": new})
    assert (await client.post("/v1/auth/refresh", json={"refresh_token": new})).status_code == 401


async def test_roles_are_isolated_and_auth_required(client):
    ch, _ = await login(client, "9876543210", "customer")
    ph, _ = await login(client, "9876543210", "provider")  # same phone, different role = different account
    assert (await client.get("/v1/provider/profile", headers=ch)).status_code == 403
    assert (await client.get("/v1/customer/bookings", headers=ph)).status_code == 403
    assert (await client.get("/v1/admin/providers", headers=ch)).status_code == 403
    assert (await client.get("/v1/me")).status_code == 401


async def test_admin_login_only_for_existing_admin(client):
    await client.post("/v1/auth/otp/request", json={"identifier": "nobody@carexhelper.com", "role": "admin"})
    r = await client.post("/v1/auth/otp/verify", json={"identifier": "nobody@carexhelper.com", "role": "admin", "code": OTP})
    assert r.status_code == 400  # no OTP was issued, and no account is created


async def test_link_second_contact(client):
    h, d = await login(client, "9876543210", "customer", "Priya")
    assert (await client.post("/v1/me/contact/otp", headers=h, json={"identifier": "priya@example.com"})).status_code == 204
    r = await client.post("/v1/me/contact/verify", headers=h, json={"identifier": "priya@example.com", "code": OTP})
    assert r.status_code == 200 and r.json()["email"] == "priya@example.com"
    # now the same person can log in with the email and reach the same account
    _, d2 = await login(client, "priya@example.com", "customer")
    assert d2["user"]["id"] == d["user"]["id"] and not d2["is_new"]
    # another account cannot claim it
    h3, _ = await login(client, "9123456789", "customer")
    r = await client.post("/v1/me/contact/otp", headers=h3, json={"identifier": "priya@example.com"})
    assert r.status_code == 409


async def test_photo_upload_validates_content(client):
    h, _ = await login(client, "9876543210", "customer")
    bad = await client.post("/v1/me/photo", headers=h, files={"file": ("x.png", b"<html>not an image</html>", "image/png")})
    assert bad.status_code == 415
    ok = await client.post("/v1/me/photo", headers=h, files={"file": ("x.png", PNG, "image/png")})
    assert ok.status_code == 200
    url = ok.json()["photo_url"]
    assert (await client.get(url)).status_code == 200
    big = await client.post("/v1/me/photo", headers=h, files={"file": ("x.png", PNG + b"0" * 6_000_000, "image/png")})
    assert big.status_code == 413
