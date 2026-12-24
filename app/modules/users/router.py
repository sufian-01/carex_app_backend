import uuid

from fastapi import APIRouter, File, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.deps import DB, CurrentUser, Customer
from app.core.errors import conflict, not_found
from app.core.storage import read_upload, storage
from app.models import Address, User
from app.modules.auth.schemas import UserOut
from app.modules.auth.service import consume_otp, issue_otp, normalize_identifier, user_out

router = APIRouter(tags=["me"])


class MeUpdate(BaseModel):
    name: str = Field(min_length=2, max_length=120)


class ContactIn(BaseModel):
    identifier: str = Field(min_length=5, max_length=254)


class ContactVerify(ContactIn):
    code: str = Field(min_length=4, max_length=8)


class AddressIn(BaseModel):
    label: str = Field(default="Home", max_length=40)
    line1: str = Field(min_length=6, max_length=255)
    city: str = Field(default="New Delhi", max_length=80)
    pincode: str | None = Field(default=None, pattern=r"^\d{6}$")
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    is_default: bool = False


class AddressOut(AddressIn):
    id: str


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser):
    return user_out(user)


@router.patch("/me", response_model=UserOut)
async def update_me(body: MeUpdate, user: CurrentUser):
    user.name = body.name.strip()
    return user_out(user)


@router.post("/me/contact/otp", status_code=204)
async def link_contact_request(body: ContactIn, user: CurrentUser, db: DB) -> Response:
    """Add your other contact (email if you signed up with phone, or vice versa). Sends a code to verify it."""
    channel, ident = normalize_identifier(body.identifier)
    col = User.email if channel == "email" else User.phone
    taken = await db.scalar(select(User.id).where(User.role == user.role, col == ident, User.id != user.id))
    if taken:
        raise conflict("contact_taken", "That contact is already used by another account")
    await issue_otp(db, channel, ident, user.role, purpose="link", user_id=user.id)
    return Response(status_code=204)


@router.post("/me/contact/verify", response_model=UserOut)
async def link_contact_verify(body: ContactVerify, user: CurrentUser, db: DB):
    channel, ident = normalize_identifier(body.identifier)
    otp = await consume_otp(db, ident, user.role, body.code, "link")
    if otp.user_id != user.id:
        raise conflict("otp_mismatch", "Code was not issued for this account")
    setattr(user, channel, ident)
    return user_out(user)


@router.post("/me/photo", response_model=UserOut)
async def upload_photo(user: CurrentUser, file: UploadFile = File(...)):
    data, _, ext = await read_upload(file, allow_pdf=False)
    user.photo_key = storage.save("photos", data, ext)
    return user_out(user)


@router.get("/media/photos/{name}", include_in_schema=True)
async def media(name: str):
    """Public profile photos only. KYC documents are never served from here."""
    path = storage.path(f"photos/{name}")
    if not path.exists():
        raise not_found("Photo")
    return FileResponse(path, headers={"Cache-Control": "public, max-age=86400"})


@router.get("/customer/addresses", response_model=list[AddressOut])
async def list_addresses(user: Customer, db: DB):
    rows = (await db.scalars(select(Address).where(Address.user_id == user.id).order_by(Address.created_at.desc()))).all()
    return [AddressOut(id=str(a.id), **{k: getattr(a, k) for k in AddressIn.model_fields}) for a in rows]


@router.post("/customer/addresses", response_model=AddressOut, status_code=201)
async def add_address(body: AddressIn, user: Customer, db: DB):
    a = Address(user_id=user.id, **body.model_dump())
    db.add(a)
    await db.flush()
    return AddressOut(id=str(a.id), **body.model_dump())


@router.delete("/customer/addresses/{aid}", status_code=204)
async def delete_address(aid: uuid.UUID, user: Customer, db: DB) -> Response:
    a = await db.get(Address, aid)
    if a is None or a.user_id != user.id:
        raise not_found("Address")
    await db.delete(a)
    return Response(status_code=204)
