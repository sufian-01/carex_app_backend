from typing import Literal

from pydantic import BaseModel, Field

Role = Literal["customer", "provider", "admin"]


class OtpRequest(BaseModel):
    identifier: str = Field(min_length=5, max_length=254, description="10-digit mobile or email")
    role: Role


class OtpVerify(OtpRequest):
    code: str = Field(min_length=4, max_length=8)
    name: str | None = Field(default=None, max_length=120)


class UserOut(BaseModel):
    id: str
    role: str
    phone: str | None
    email: str | None
    name: str
    photo_url: str | None


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    user: UserOut
    is_new: bool = False


class RefreshIn(BaseModel):
    refresh_token: str
