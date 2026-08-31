"""Shared FastAPI dependencies: db session, current principal, permission guard."""
from __future__ import annotations

from collections.abc import Iterator

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.auth import Principal, authenticator
from app.db import SessionLocal


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_principal(request: Request, db: Session = Depends(get_db)) -> Principal:
    p = authenticator.authenticate(request, db)
    if not p:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated.")
    return p


def require(permission: str):
    """Route dependency: 403 unless the principal holds ``permission``.

    Object-level scoping ("own requisition only") is enforced in each router's
    query, not here — this only gates whether the action is allowed at all.
    """
    def _guard(principal: Principal = Depends(get_principal)) -> Principal:
        if not principal.has(permission):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Missing permission: {permission}")
        return principal
    return _guard
