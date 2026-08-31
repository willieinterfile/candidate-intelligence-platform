"""Append-only audit log. Every model call and every human action lands here."""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from sqlalchemy import String, Text
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.db import Base, TimestampMixin, UUIDPKMixin


class AuditEvent(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "audit_events"

    actor_type: Mapped[str] = mapped_column(String(16))          # "user" | "system"
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(64), index=True)  # e.g. "rubric.approve", "gateway.call"
    entity_type: Mapped[str | None] = mapped_column(String(48), nullable=True)
    entity_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)  # short, non-PII summary


def record(
    db: Session,
    *,
    action: str,
    actor_type: str = "system",
    actor_id: str | None = None,
    entity_type: str | None = None,
    entity_id: str | uuid.UUID | None = None,
    payload: Any | None = None,
    detail: str | None = None,
) -> AuditEvent:
    payload_hash = None
    if payload is not None:
        blob = json.dumps(payload, sort_keys=True, default=str).encode()
        payload_hash = hashlib.sha256(blob).hexdigest()
    ev = AuditEvent(
        actor_type=actor_type,
        actor_id=str(actor_id) if actor_id else None,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id else None,
        payload_hash=payload_hash,
        detail=detail,
    )
    db.add(ev)
    db.flush()
    return ev
