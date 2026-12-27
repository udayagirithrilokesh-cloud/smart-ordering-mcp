"""Evaluation token endpoint: creates an isolated user with city-centre coordinates."""

import secrets

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth import hash_password, issue_token, new_user_id
from app.config import CITY_CENTERS
from app.db import get_db
from app.models import User
from app.schemas import EvalTokenRequest, EvalTokenResponse

router = APIRouter(prefix="/api/eval", tags=["eval"])


@router.post("/token", response_model=EvalTokenResponse)
def create_eval_token(payload: EvalTokenRequest, db: Session = Depends(get_db)) -> EvalTokenResponse:
    lat, lng = CITY_CENTERS[payload.city]
    uid = new_user_id()
    allergens = list(dict.fromkeys(a.strip().lower() for a in payload.allergens if a.strip()))
    user = User(
        id=uid,
        email=f"eval-{uid}@twiggy.local",
        password_hash=hash_password(secrets.token_urlsafe(18)),
        name=f"Eval User ({payload.diet}, {payload.city})",
        address=payload.address or f"{payload.city} City Centre",
        city=payload.city,
        lat=lat,
        lng=lng,
        diet=payload.diet,
        allergens=allergens,
        default_budget=payload.budget,
        is_eval=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    raw_token, tok = issue_token(db, user, label="eval")
    return EvalTokenResponse(token=raw_token, user_id=user.id, expires_at=tok.expires_at)
