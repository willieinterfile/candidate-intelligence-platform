"""Shared bits for workers: a DB session context manager and a gateway instance."""
from __future__ import annotations

from contextlib import contextmanager

from app.db import SessionLocal
from gateway.client import GatewayClient

gateway = GatewayClient()


@contextmanager
def db_session():
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
