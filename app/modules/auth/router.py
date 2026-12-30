from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.modules.auth import service
from app.modules.auth.schemas import OtpRequest, OtpVerify, RefreshIn, TokenOut

router = APIRouter(prefix="/auth", tags=["auth"])


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


@router.get("/channels")
async def channels():
    """Which sign-in methods are available (email / phone)."""
    from app.modules.notifications.service import channels as ch
    return ch()


@router.post("/otp/request", status_code=204)
async def otp_request(body: OtpRequest, request: Request, db: DB) -> Response:
    """Send a one-time code to a phone number OR an email. Same response whether or not the account exists."""
    await service.request_login_otp(db, body.identifier, body.role, _ip(request))
    return Response(status_code=204)


@router.post("/otp/verify", response_model=TokenOut)
async def otp_verify(body: OtpVerify, request: Request, db: DB):
    """Verify the code. Creates the account on first login (customer/provider)."""
    return await service.verify_login(db, body.identifier, body.role, body.code, body.name, _ip(request))


class PasswordLogin(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class AdminStart(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    forgot: bool = False


class AdminSetPassword(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    code: str = Field(min_length=4, max_length=8)
    password: str = Field(min_length=10, max_length=128)


@router.post("/admin/start")
async def admin_start(body: AdminStart, request: Request, db: DB):
    """Step 1 of team sign-in: which screen next ('password' or 'code'). Sends the emailed code when needed."""
    return {"step": await service.admin_start(db, body.email, body.forgot, _ip(request))}


@router.post("/admin/set-password", response_model=TokenOut)
async def admin_set_password(body: AdminSetPassword, request: Request, db: DB):
    """Emailed code + new password: first sign-in or forgot password. Signs the person in."""
    return await service.admin_set_password(db, body.email, body.code, body.password, _ip(request))


@router.post("/admin/login", response_model=TokenOut)
async def admin_password_login(body: PasswordLogin, request: Request, db: DB):
    """Team sign-in with a password (set it from the admin panel after your first emailed-code sign-in)."""
    return await service.password_login(db, body.email, body.password, _ip(request))


@router.post("/refresh", response_model=TokenOut)
async def refresh(body: RefreshIn, db: DB):
    return await service.refresh(db, body.refresh_token)


@router.post("/logout", status_code=204)
async def logout(body: RefreshIn, db: DB) -> Response:
    await service.logout(db, body.refresh_token)
    return Response(status_code=204)
