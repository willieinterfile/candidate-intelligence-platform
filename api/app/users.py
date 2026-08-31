"""User & role administration — the `user.manage` surface (HR Admin only).

No self-service in Phase 0: an admin creates accounts, assigns roles and resets
passwords. The auth *mechanism* (hashing, sessions) lives in auth.py; this is
just CRUD over it.
"""
from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record
from app.auth import Principal, Role, User, hash_password
from app.deps import get_db, require
from app.rbac import ROLE_PERMISSIONS, USER_MANAGE

router = APIRouter(prefix="/users", tags=["users"])

_VALID_ROLES = set(ROLE_PERMISSIONS)


class UserOut(BaseModel):
    id: uuid.UUID
    email: str
    display_name: str
    status: str
    roles: list[str]

    @classmethod
    def of(cls, u: User) -> "UserOut":
        return cls(id=u.id, email=u.email, display_name=u.display_name,
                   status=u.status, roles=sorted(r.key for r in u.roles))


class UserCreate(BaseModel):
    email: EmailStr
    display_name: str
    password: str
    roles: list[str] = []


class UserUpdate(BaseModel):
    display_name: str | None = None
    status: Literal["active", "disabled"] | None = None
    roles: list[str] | None = None


class PasswordReset(BaseModel):
    password: str


def _roles(db: Session, keys: list[str]) -> list[Role]:
    bad = [k for k in keys if k not in _VALID_ROLES]
    if bad:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            f"unknown role(s): {bad}; valid: {sorted(_VALID_ROLES)}")
    return [db.get(Role, k) for k in keys]


@router.get("", response_model=list[UserOut])
def list_users(db: Session = Depends(get_db),
               principal: Principal = Depends(require(USER_MANAGE))):
    return [UserOut.of(u) for u in db.scalars(select(User).order_by(User.email))]


@router.post("", response_model=UserOut, status_code=201)
def create_user(body: UserCreate, db: Session = Depends(get_db),
                principal: Principal = Depends(require(USER_MANAGE))):
    if len(body.password) < 8:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Password must be at least 8 characters.")
    if db.scalar(select(User).where(User.email == body.email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "A user with that email already exists.")
    u = User(email=body.email, display_name=body.display_name,
             password_hash=hash_password(body.password), roles=_roles(db, body.roles))
    db.add(u)
    db.flush()
    record(db, action="user.create", actor_type="user", actor_id=principal.user_id,
           entity_type="user", entity_id=u.id, detail=f"{u.email} roles={sorted(body.roles)}")
    db.commit()
    return UserOut.of(u)


@router.patch("/{user_id}", response_model=UserOut)
def update_user(user_id: uuid.UUID, body: UserUpdate, db: Session = Depends(get_db),
                principal: Principal = Depends(require(USER_MANAGE))):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found.")
    if body.display_name is not None:
        u.display_name = body.display_name
    if body.status is not None:
        if body.status == "disabled" and u.id == principal.user_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "You cannot disable your own account.")
        u.status = body.status
    if body.roles is not None:
        u.roles = _roles(db, body.roles)
    db.flush()
    record(db, action="user.update", actor_type="user", actor_id=principal.user_id,
           entity_type="user", entity_id=u.id,
           detail=f"status={u.status} roles={sorted(r.key for r in u.roles)}")
    db.commit()
    return UserOut.of(u)


@router.post("/{user_id}/password", status_code=204)
def reset_password(user_id: uuid.UUID, body: PasswordReset, db: Session = Depends(get_db),
                   principal: Principal = Depends(require(USER_MANAGE))):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found.")
    if len(body.password) < 8:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Password must be at least 8 characters.")
    u.password_hash = hash_password(body.password)
    record(db, action="user.password_reset", actor_type="user", actor_id=principal.user_id,
           entity_type="user", entity_id=u.id, detail="password reset by admin")
    db.commit()
