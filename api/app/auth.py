"""Custom RBAC: models, password hashing, Redis-backed sessions, and the auth
routes. Everything an external identity provider would replace sits behind
``Authenticator`` / ``get_principal`` — nothing else changes when you swap it.
"""
from __future__ import annotations

import json
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import redis
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr
from sqlalchemy import ForeignKey, String, Table, Column, select
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from app.config import settings
from app.db import Base, SessionLocal, TimestampMixin, UUIDPKMixin
from app.rbac import ROLE_PERMISSIONS

_ph = PasswordHasher()
_redis = redis.Redis.from_url(settings.redis_url, decode_responses=True)


# --- models ---------------------------------------------------------------

user_roles = Table(
    "user_roles", Base.metadata,
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("role_key", ForeignKey("roles.key", ondelete="CASCADE"), primary_key=True),
)


class Role(Base):
    __tablename__ = "roles"
    key: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(String(255), default="")


class User(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "users"
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16), default="active")  # active | disabled
    roles: Mapped[list[Role]] = relationship(secondary=user_roles, lazy="selectin")

    def permission_set(self) -> frozenset[str]:
        perms: set[str] = set()
        for r in self.roles:
            perms.update(ROLE_PERMISSIONS.get(r.key, []))
        return frozenset(perms)


# --- password hashing ---------------------------------------------------

def hash_password(raw: str) -> str:
    return _ph.hash(raw)


def verify_password(hash_: str, raw: str) -> bool:
    try:
        _ph.verify(hash_, raw)
        return True
    except VerifyMismatchError:
        return False


# --- sessions (Redis) --------------------------------------------------

def _skey(sid: str) -> str:
    return f"session:{sid}"


def create_session(user_id: uuid.UUID) -> str:
    sid = secrets.token_urlsafe(32)
    _redis.setex(_skey(sid), settings.session_ttl_seconds, json.dumps({"user_id": str(user_id)}))
    return sid


def read_session(sid: str) -> uuid.UUID | None:
    raw = _redis.get(_skey(sid))
    if not raw:
        return None
    return uuid.UUID(json.loads(raw)["user_id"])


def destroy_session(sid: str) -> None:
    _redis.delete(_skey(sid))


# --- principal + authenticator ---------------------------------------

@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    email: str
    display_name: str
    roles: frozenset[str]
    permissions: frozenset[str]

    def has(self, permission: str) -> bool:
        return permission in self.permissions


class Authenticator(Protocol):
    """Swap this for an OIDC implementation later. Callers depend on the
    Principal it returns, not on how it got there."""
    def authenticate(self, request: Request, db: Session) -> Principal | None: ...


class SessionAuthenticator:
    def authenticate(self, request: Request, db: Session) -> Principal | None:
        sid = request.cookies.get(settings.session_cookie)
        if not sid:
            return None
        user_id = read_session(sid)
        if not user_id:
            return None
        user = db.get(User, user_id)
        if not user or user.status != "active":
            return None
        return Principal(
            user_id=user.id,
            email=user.email,
            display_name=user.display_name,
            roles=frozenset(r.key for r in user.roles),
            permissions=user.permission_set(),
        )


authenticator: Authenticator = SessionAuthenticator()


# --- routes ----------------------------------------------------------

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class MeOut(BaseModel):
    user_id: uuid.UUID
    email: str
    display_name: str
    roles: list[str]
    permissions: list[str]


def _db() -> Session:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.post("/login", response_model=MeOut)
def login(body: LoginIn, response: Response, db: Session = Depends(_db)):
    user = db.scalar(select(User).where(User.email == body.email))
    # Same error whether the user exists or not.
    if not user or user.status != "active" or not verify_password(user.password_hash, body.password):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password.")
    sid = create_session(user.id)
    response.set_cookie(
        settings.session_cookie, sid,
        httponly=True, samesite="lax", secure=False,  # secure=True behind TLS in prod
        max_age=settings.session_ttl_seconds, path="/",
    )
    return MeOut(
        user_id=user.id, email=user.email, display_name=user.display_name,
        roles=sorted(r.key for r in user.roles), permissions=sorted(user.permission_set()),
    )


@router.post("/logout")
def logout(request: Request, response: Response):
    sid = request.cookies.get(settings.session_cookie)
    if sid:
        destroy_session(sid)
    response.delete_cookie(settings.session_cookie, path="/")
    return {"ok": True}


@router.get("/me", response_model=MeOut)
def me(request: Request, db: Session = Depends(_db)):
    p = authenticator.authenticate(request, db)
    if not p:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated.")
    return MeOut(
        user_id=p.user_id, email=p.email, display_name=p.display_name,
        roles=sorted(p.roles), permissions=sorted(p.permissions),
    )
