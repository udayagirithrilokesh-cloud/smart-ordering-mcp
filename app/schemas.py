"""Pydantic v2 request/response schemas shared across REST API and MCP tools."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.config import CITY_CANONICAL, DietType


def _validate_city(value: str) -> str:
    canonical = CITY_CANONICAL.get(value.strip().lower())
    if not canonical:
        allowed = ", ".join(sorted(CITY_CANONICAL.values()))
        raise ValueError(f"Unknown city '{value}'. Allowed: {allowed}")
    return canonical


# ---------------------------------------------------------------------------
# Auth & Profile
# ---------------------------------------------------------------------------

class SignupRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=6, max_length=128)
    name: str = Field(default="Guest", min_length=1, max_length=120)
    address: str = Field(default="City Centre", min_length=1, max_length=300)
    city: str
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    diet: DietType = "veg"
    allergens: list[str] = Field(default_factory=list)
    default_budget: int = Field(default=500, gt=0, le=100000)

    @field_validator("email")
    @classmethod
    def norm_email(cls, v: str) -> str:
        s = v.strip().lower()
        if "@" not in s or "." not in s.split("@")[-1]:
            raise ValueError("Invalid email address")
        return s

    @field_validator("city")
    @classmethod
    def check_city(cls, v: str) -> str:
        return _validate_city(v)


class LoginRequest(BaseModel):
    email: str
    password: str

    @field_validator("email")
    @classmethod
    def norm_email(cls, v: str) -> str:
        return v.strip().lower()


class ProfileUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    address: str | None = Field(default=None, min_length=1, max_length=300)
    city: str | None = None
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    diet: DietType | None = None
    allergens: list[str] | None = None
    default_budget: int | None = Field(default=None, gt=0, le=100000)

    @field_validator("city")
    @classmethod
    def check_city(cls, v: str | None) -> str | None:
        return _validate_city(v) if v is not None else None


class UserProfile(BaseModel):
    id: str
    email: str
    name: str
    address: str
    city: str
    lat: float
    lng: float
    diet: DietType
    allergens: list[str]
    default_budget: int


class AuthResponse(BaseModel):
    token: str
    expires_at: datetime
    user: UserProfile


class EvalTokenRequest(BaseModel):
    diet: DietType
    allergens: list[str] = Field(default_factory=list)
    city: str
    budget: int = Field(default=500, gt=0, le=100000)
    address: str | None = Field(default=None, min_length=1, max_length=300)

    @field_validator("city")
    @classmethod
    def check_city(cls, v: str) -> str:
        return _validate_city(v)


class EvalTokenResponse(BaseModel):
    token: str
    user_id: str
    expires_at: datetime


# ---------------------------------------------------------------------------
# Commerce & MCP tool outputs (NEVER include restaurant description!)
# ---------------------------------------------------------------------------

class DishOut(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float


class RestaurantSummary(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    distance_km: float
    eta_minutes: int
    matching_dishes: list[DishOut] = Field(default_factory=list)


class SearchResult(BaseModel):
    city: str
    total_restaurants: int
    restaurants: list[RestaurantSummary]
    note: str | None = None


class MenuResult(BaseModel):
    restaurant_id: str
    restaurant_name: str
    city: str
    cuisine: str
    rating: float
    open_hours: str
    is_open: bool
    distance_km: float
    eta_minutes: int
    dishes: list[DishOut]
    filtered_out_count: int
    note: str | None = None


class CartItemOut(BaseModel):
    dish_id: str
    name: str
    unit_price: int
    quantity: int
    line_total: int
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    prep_minutes: int


class CartOut(BaseModel):
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    is_open: bool | None = None
    items: list[CartItemOut] = Field(default_factory=list)
    total: int = 0
    item_count: int = 0
    eta_minutes: int | None = None


class PreviewOrderOut(BaseModel):
    confirmation_id: str
    restaurant_id: str
    restaurant_name: str
    items: list[CartItemOut]
    total: int
    address: str
    city: str
    eta_minutes: int
    expires_at: datetime
    budget: int
    warnings: list[str] = Field(default_factory=list)
    over_budget: bool = False
    requires_extra_confirmation: bool = False


class PlaceOrderOut(BaseModel):
    order_id: str
    status: str
    restaurant_id: str
    restaurant_name: str
    items: list[CartItemOut]
    total: int
    delivery_address: str
    eta_minutes: int
    placed_at: datetime


class OrderStatusOut(BaseModel):
    order_id: str
    status: str
    restaurant_id: str
    restaurant_name: str
    items: list[CartItemOut]
    total: int
    delivery_address: str
    eta_minutes: int
    placed_at: datetime
    cancelled_at: datetime | None = None
    can_cancel: bool
