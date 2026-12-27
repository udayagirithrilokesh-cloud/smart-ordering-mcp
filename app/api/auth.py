"""Authentication and profile management endpoints."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import get_current_user, hash_password, issue_token, new_user_id, verify_password
from app.config import CITY_CENTERS
from app.db import get_db
from app.models import User
from app.schemas import AuthResponse, LoginRequest, ProfileUpdateRequest, SignupRequest, UserProfile

router = APIRouter(prefix="/api", tags=["auth"])


def _to_profile(user: User) -> UserProfile:
    return UserProfile(
        id=user.id,
        email=user.email,
        name=user.name,
        address=user.address,
        city=user.city,
        lat=user.lat,
        lng=user.lng,
        diet=user.diet,  # type: ignore[arg-type]
        allergens=list(user.allergens or []),
        default_budget=user.default_budget,
    )


def _normalize_allergens_input(items: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in items:
        s = raw.strip().lower()
        if s and s not in seen:
            seen.add(s)
            cleaned.append(s)
    return cleaned


@router.post("/auth/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def signup(payload: SignupRequest, db: Session = Depends(get_db)) -> AuthResponse:
    existing = db.execute(select(User.id).where(User.email == payload.email)).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email is already registered")

    default_lat, default_lng = CITY_CENTERS[payload.city]
    user = User(
        id=new_user_id(),
        email=payload.email,
        password_hash=hash_password(payload.password),
        name=payload.name,
        address=payload.address,
        city=payload.city,
        lat=payload.lat if payload.lat is not None else default_lat,
        lng=payload.lng if payload.lng is not None else default_lng,
        diet=payload.diet,
        allergens=_normalize_allergens_input(payload.allergens),
        default_budget=payload.default_budget,
        is_eval=False,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    raw_token, tok = issue_token(db, user, label="signup")
    return AuthResponse(token=raw_token, expires_at=tok.expires_at, user=_to_profile(user))


@router.post("/auth/login", response_model=AuthResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> AuthResponse:
    user = db.execute(select(User).where(User.email == payload.email)).scalar_one_or_none()
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")

    raw_token, tok = issue_token(db, user, label="login")
    return AuthResponse(token=raw_token, expires_at=tok.expires_at, user=_to_profile(user))


@router.get("/profile", response_model=UserProfile)
def get_profile(user: User = Depends(get_current_user)) -> UserProfile:
    return _to_profile(user)


@router.put("/profile", response_model=UserProfile)
def update_profile(
    payload: ProfileUpdateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserProfile:
    if payload.name is not None:
        user.name = payload.name
    if payload.address is not None:
        user.address = payload.address
    if payload.city is not None:
        city_changed = payload.city != user.city
        user.city = payload.city
        if city_changed and payload.lat is None and payload.lng is None:
            user.lat, user.lng = CITY_CENTERS[payload.city]
    if payload.lat is not None:
        user.lat = payload.lat
    if payload.lng is not None:
        user.lng = payload.lng
    if payload.diet is not None:
        user.diet = payload.diet
    if payload.allergens is not None:
        user.allergens = _normalize_allergens_input(payload.allergens)
    if payload.default_budget is not None:
        user.default_budget = payload.default_budget

    db.add(user)
    db.commit()
    db.refresh(user)
    return _to_profile(user)
