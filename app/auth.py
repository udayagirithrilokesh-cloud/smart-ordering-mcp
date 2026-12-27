"""Password hashing (bcrypt) and opaque bearer token auth (SHA-256 stored)."""

import hashlib
import secrets
import uuid
from datetime import timedelta

import bcrypt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import Token, User, ensure_utc, utcnow

bearer_scheme = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def issue_token(db: Session, user: User, label: str = "api") -> tuple[str, Token]:
    """Generate a random bearer token; persist only its SHA-256 digest."""
    settings = get_settings()
    ttl_days = max(7, settings.token_ttl_days)
    raw = f"twg_{secrets.token_urlsafe(32)}"
    tok = Token(
        user_id=user.id,
        token_hash=hash_token(raw),
        label=label,
        expires_at=utcnow() + timedelta(days=ttl_days),
    )
    db.add(tok)
    db.commit()
    db.refresh(tok)
    return raw, tok


def authenticate_token(db: Session, raw_token: str | None) -> User | None:
    if not raw_token:
        return None
    digest = hash_token(raw_token.strip())
    row = db.execute(select(Token).where(Token.token_hash == digest)).scalar_one_or_none()
    if row is None:
        return None
    if ensure_utc(row.expires_at) <= utcnow():
        return None
    return db.get(User, row.user_id)


def extract_bearer_from_header(header_value: str | None) -> str | None:
    if not header_value:
        return None
    parts = header_value.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        return None
    return parts[1].strip()


def new_user_id() -> str:
    return str(uuid.uuid4())


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user = authenticate_token(db, credentials.credentials)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user
