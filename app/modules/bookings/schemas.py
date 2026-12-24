import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class BookingCreate(BaseModel):
    service_slug: str
    address_id: uuid.UUID | None = None
    address_line: str | None = Field(default=None, min_length=6, max_length=255)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    hours: int = Field(ge=1, le=12)
    scheduled_at: datetime | None = None
    note: str = Field(default="", max_length=500)
    provider_id: uuid.UUID | None = None


class PayIn(BaseModel):
    mode: Literal["online", "cash"]


class CancelIn(BaseModel):
    reason: str | None = Field(default=None, max_length=255)


class ReviewIn(BaseModel):
    rating: int = Field(ge=1, le=5)
    text: str = Field(default="", max_length=1000)


class StartIn(BaseModel):
    code: str = Field(min_length=4, max_length=4, pattern=r"^\d{4}$")


class PartyOut(BaseModel):
    id: str
    name: str
    photo_url: str | None
    rating: float | None = None
    phone: str | None = None


class BookingOut(BaseModel):
    id: str
    status: str
    service_slug: str
    service_name: str
    hours: int
    scheduled_at: datetime | None
    address_line: str
    lat: float
    lng: float
    price_paise: int
    fee_paise: int
    total_paise: int
    pay_mode: str | None
    cash_lock_paise: int
    note: str
    start_code: str | None  # customer only, once confirmed
    provider: PartyOut | None
    customer: PartyOut | None = None
    can_review: bool = False
    created_at: datetime


class ProviderCard(BaseModel):
    id: str
    name: str
    photo_url: str | None
    rating: float
    rating_count: int
    years_exp: int
    jobs_done: int
    languages: str
    bio: str
    distance_km: float
    rate_paise: int


class ReviewOut(BaseModel):
    rating: int
    text: str
    created_at: datetime


class ProviderDetail(ProviderCard):
    reviews: list[ReviewOut]


class OfferOut(BaseModel):
    id: str
    booking_id: str
    service_name: str
    hours: int
    distance_km: float
    area: str
    scheduled_at: datetime | None
    earn_paise: int
    note: str
    seconds_left: int


class EarningsOut(BaseModel):
    balance_paise: int
    jobs_done: int
    entries: list[dict]
