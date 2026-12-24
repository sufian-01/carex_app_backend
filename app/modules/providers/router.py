import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from app.core.config import settings
from app.core.db import utcnow
from app.core.deps import DB, Provider
from app.core.errors import AppError, bad_request, conflict, not_found
from app.core.storage import read_upload, storage
from app.models import ProviderDocument, ProviderProfile, ProviderService, Service
from app.modules.catalog.router import zone_for

router = APIRouter(prefix="/provider", tags=["provider"])

DocType = Literal["govt_id", "address_proof", "certificate"]
EDITABLE = {"draft", "needs_info", "rejected"}


class ProfileIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    bio: str = Field(default="", max_length=1000)
    years_exp: int = Field(ge=0, le=60)
    languages: str = Field(default="", max_length=120)


class ServiceRate(BaseModel):
    service_slug: str
    rate_paise: int = Field(ge=5000, le=500000)


class DocOut(BaseModel):
    id: str
    doc_type: str
    status: str
    note: str | None


class ProfileOut(BaseModel):
    name: str
    photo_url: str | None
    bio: str
    years_exp: int
    languages: str
    review_status: str
    review_note: str | None
    is_online: bool
    rating_avg: float
    rating_count: int
    jobs_done: int
    services: list[ServiceRate]
    documents: list[DocOut]
    missing: list[str]


class OnlineIn(BaseModel):
    online: bool
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)


class LocationIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


async def _profile(db, user) -> ProviderProfile:
    p = await db.get(ProviderProfile, user.id)
    if p is None:  # defensive: created at signup
        p = ProviderProfile(user_id=user.id)
        db.add(p)
        await db.flush()
    return p


async def _missing(db, user, p) -> list[str]:
    miss = []
    if len(user.name.strip()) < 2:
        miss.append("name")
    if not user.photo_key:
        miss.append("photo")
    svc = await db.scalar(select(ProviderService.id).where(ProviderService.provider_id == user.id).limit(1))
    if not svc:
        miss.append("services")
    types = set((await db.scalars(select(ProviderDocument.doc_type).where(
        ProviderDocument.provider_id == user.id, ProviderDocument.status != "rejected"))).all())
    miss += [d for d in ("govt_id", "address_proof") if d not in types]
    return miss


async def build_profile(db, user) -> ProfileOut:
    p = await _profile(db, user)
    rates = (await db.execute(select(Service.slug, ProviderService.rate_paise).join(
        ProviderService, ProviderService.service_id == Service.id).where(ProviderService.provider_id == user.id))).all()
    docs = (await db.scalars(select(ProviderDocument).where(ProviderDocument.provider_id == user.id)
                             .order_by(ProviderDocument.created_at))).all()
    return ProfileOut(name=user.name, photo_url=f"/v1/media/{user.photo_key}" if user.photo_key else None, bio=p.bio,
                      years_exp=p.years_exp, languages=p.languages, review_status=p.review_status,
                      review_note=p.review_note, is_online=p.is_online, rating_avg=round(p.rating_avg, 2),
                      rating_count=p.rating_count, jobs_done=p.jobs_done,
                      services=[ServiceRate(service_slug=s, rate_paise=r) for s, r in rates],
                      documents=[DocOut(id=str(d.id), doc_type=d.doc_type, status=d.status, note=d.note) for d in docs],
                      missing=await _missing(db, user, p))


@router.get("/profile", response_model=ProfileOut)
async def get_profile(user: Provider, db: DB):
    return await build_profile(db, user)


@router.put("/profile", response_model=ProfileOut)
async def put_profile(body: ProfileIn, user: Provider, db: DB):
    p = await _profile(db, user)
    if p.review_status not in EDITABLE and p.review_status != "approved":
        raise conflict("locked", "Profile is under review and cannot be edited right now")
    user.name = body.name.strip()
    p.bio, p.years_exp, p.languages = body.bio, body.years_exp, body.languages
    return await build_profile(db, user)


@router.put("/services", response_model=ProfileOut)
async def put_services(body: list[ServiceRate], user: Provider, db: DB):
    if not body:
        raise bad_request("no_services", "Pick at least one service")
    slugs = {r.service_slug for r in body}
    svcs = {s.slug: s for s in (await db.scalars(select(Service).where(Service.slug.in_(slugs), Service.active.is_(True)))).all()}
    if slugs - svcs.keys():
        raise bad_request("unknown_service", f"Unknown service: {', '.join(sorted(slugs - svcs.keys()))}")
    await db.execute(delete(ProviderService).where(ProviderService.provider_id == user.id))
    for r in body:
        db.add(ProviderService(provider_id=user.id, service_id=svcs[r.service_slug].id, rate_paise=r.rate_paise))
    await db.flush()
    return await build_profile(db, user)


@router.post("/documents", response_model=DocOut, status_code=201)
async def upload_document(user: Provider, db: DB, doc_type: Annotated[DocType, Form()], file: UploadFile = File(...)):
    p = await _profile(db, user)
    if p.review_status not in EDITABLE:
        raise conflict("locked", "Documents cannot be changed while your application is under review")
    data, mime, ext = await read_upload(file, allow_pdf=True)
    d = ProviderDocument(provider_id=user.id, doc_type=doc_type, file_key=storage.save("docs", data, ext), mime=mime)
    db.add(d)
    await db.flush()
    return DocOut(id=str(d.id), doc_type=d.doc_type, status=d.status, note=d.note)


@router.get("/documents/{did}/file")
async def own_document(did: uuid.UUID, user: Provider, db: DB):
    d = await db.get(ProviderDocument, did)
    if d is None or d.provider_id != user.id:
        raise not_found("Document")
    return FileResponse(storage.path(d.file_key), media_type=d.mime, headers={"Cache-Control": "private, no-store"})


@router.post("/submit-review", response_model=ProfileOut)
async def submit_review(user: Provider, db: DB):
    p = await _profile(db, user)
    if p.review_status not in EDITABLE:
        raise conflict("already_submitted", "Your application is already submitted or approved")
    miss = await _missing(db, user, p)
    if miss:
        raise AppError(422, "incomplete", f"Missing: {', '.join(miss)}")
    p.review_status, p.submitted_at, p.review_note = "submitted", utcnow(), None
    return await build_profile(db, user)


@router.post("/online", response_model=ProfileOut)
async def set_online(body: OnlineIn, user: Provider, db: DB):
    p = await _profile(db, user)
    if p.review_status != "approved":
        raise AppError(403, "not_approved", "You can go online once CareX approves your application")
    if body.online:
        if body.lat is None or body.lng is None:
            raise bad_request("location_required", "Location is needed to go online")
        if await zone_for(db, body.lat, body.lng) is None:
            raise AppError(422, "outside_zone", "You are outside our service area")
        p.lat, p.lng, p.loc_updated_at = body.lat, body.lng, utcnow()
    p.is_online = body.online
    return await build_profile(db, user)


@router.post("/location", status_code=204)
async def update_location(body: LocationIn, user: Provider, db: DB) -> Response:
    p = await _profile(db, user)
    if p.is_online:
        p.lat, p.lng, p.loc_updated_at = body.lat, body.lng, utcnow()
    return Response(status_code=204)


__all__ = ["router", "settings"]
