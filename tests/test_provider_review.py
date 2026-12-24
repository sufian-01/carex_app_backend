from tests.conftest import LAT, LNG, PNG, approved_provider, login


async def test_cannot_submit_incomplete(client):
    h, _ = await login(client, "9111111111", "provider", "Aisha")
    r = await client.post("/v1/provider/submit-review", headers=h)
    assert r.status_code == 422 and "photo" in r.json()["error"]["message"]


async def test_cannot_go_online_before_approval(client):
    h, _ = await login(client, "9111111111", "provider", "Aisha")
    r = await client.post("/v1/provider/online", headers=h, json={"online": True, "lat": LAT, "lng": LNG})
    assert r.status_code == 403


async def test_full_review_cycle_with_request_info(client):
    h, d = await login(client, "9111111111", "provider", "Aisha")
    pid = d["user"]["id"]
    await client.put("/v1/provider/services", headers=h, json=[{"service_slug": "hospital", "rate_paise": 30000}])
    await client.put("/v1/provider/profile", headers=h, json={"name": "Aisha Khan", "years_exp": 3})
    await client.post("/v1/me/photo", headers=h, files={"file": ("p.png", PNG, "image/png")})
    docs = {}
    for t in ("govt_id", "address_proof"):
        r = await client.post("/v1/provider/documents", headers=h, data={"doc_type": t}, files={"file": ("d.png", PNG, "image/png")})
        docs[t] = r.json()["id"]
    assert (await client.post("/v1/provider/submit-review", headers=h)).json()["review_status"] == "submitted"
    # locked while under review
    r = await client.post("/v1/provider/documents", headers=h, data={"doc_type": "certificate"}, files={"file": ("d.png", PNG, "image/png")})
    assert r.status_code == 409

    ah, _ = await login(client, "admin@carexhelper.com", "admin")
    queue = (await client.get("/v1/admin/providers?status=submitted", headers=ah)).json()
    assert [q["provider_id"] for q in queue] == [pid]
    # request-info requires a note
    assert (await client.post(f"/v1/admin/providers/{pid}/request-info", headers=ah, json={})).status_code == 409
    r = await client.post(f"/v1/admin/providers/{pid}/request-info", headers=ah,
                          json={"note": "ID photo is blurry", "rejected_document_ids": [docs["govt_id"]]})
    assert r.json()["profile"]["review_status"] == "needs_info"

    # provider fixes and resubmits
    prof = (await client.get("/v1/provider/profile", headers=h)).json()
    assert prof["review_note"] == "ID photo is blurry" and "govt_id" in prof["missing"]
    await client.post("/v1/provider/documents", headers=h, data={"doc_type": "govt_id"}, files={"file": ("d.png", PNG, "image/png")})
    assert (await client.post("/v1/provider/submit-review", headers=h)).status_code == 200
    r = await client.post(f"/v1/admin/providers/{pid}/approve", headers=ah)
    assert r.status_code == 200 and r.json()["profile"]["review_status"] == "approved"
    actions = [e["action"] for e in r.json()["events"]]
    assert actions == ["needs_info", "approved"]
    # approving twice is rejected
    assert (await client.post(f"/v1/admin/providers/{pid}/approve", headers=ah)).status_code == 409
    # notification delivered
    notes = (await client.get("/v1/notifications", headers=h)).json()
    assert {n["kind"] for n in notes} >= {"review.needs_info", "review.approved"}


async def test_kyc_documents_are_private(client):
    h, pid = await approved_provider(client)
    docs = (await client.get("/v1/provider/profile", headers=h)).json()["documents"]
    did = docs[0]["id"]
    assert (await client.get(f"/v1/provider/documents/{did}/file", headers=h)).status_code == 200
    ch, _ = await login(client, "9876543210", "customer")
    assert (await client.get(f"/v1/admin/documents/{did}/file", headers=ch)).status_code == 403
    h2, _ = await login(client, "9222222222", "provider", "Other")
    assert (await client.get(f"/v1/provider/documents/{did}/file", headers=h2)).status_code == 404
    # docs folder is not reachable through the public media route
    assert (await client.get("/v1/media/docs/" + "a" * 32 + ".png")).status_code in (404, 400)
    ah, _ = await login(client, "admin@carexhelper.com", "admin")
    assert (await client.get(f"/v1/admin/documents/{did}/file", headers=ah)).status_code == 200


async def test_outside_zone_cannot_go_online(client):
    h, _ = await login(client, "9111111111", "provider", "Aisha")
    await client.put("/v1/provider/profile", headers=h, json={"name": "Aisha Khan", "years_exp": 3})
    await client.put("/v1/provider/services", headers=h, json=[{"service_slug": "hospital", "rate_paise": 30000}])
    await client.post("/v1/me/photo", headers=h, files={"file": ("p.png", PNG, "image/png")})
    for t in ("govt_id", "address_proof"):
        await client.post("/v1/provider/documents", headers=h, data={"doc_type": t}, files={"file": ("d.png", PNG, "image/png")})
    await client.post("/v1/provider/submit-review", headers=h)
    ah, _ = await login(client, "admin@carexhelper.com", "admin")
    pid = (await client.get("/v1/admin/providers", headers=ah)).json()[0]["provider_id"]
    await client.post(f"/v1/admin/providers/{pid}/approve", headers=ah)
    r = await client.post("/v1/provider/online", headers=h, json={"online": True, "lat": 19.07, "lng": 72.87})  # Mumbai
    assert r.status_code == 422 and r.json()["error"]["code"] == "outside_zone"
