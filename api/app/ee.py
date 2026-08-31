"""Employment Equity data — SEGREGATED.

╔══════════════════════════════════════════════════════════════════════════╗
║  DO NOT import this module from anything that scores, ranks, or filters   ║
║  candidates:  app.assessments, app.rubrics, app.pipeline, gateway/,       ║
║  workers/evaluate.py, workers/oad.py                                      ║
║                                                                          ║
║  EE data exists only for Employment Equity reporting and adverse-impact   ║
║  monitoring. It is never an input to a decision about a person.           ║
║  A CI import-boundary check enforces this — see platform/docs/rbac.md.    ║
╚══════════════════════════════════════════════════════════════════════════╝

Held in its own Postgres schema ("ee") and reachable only by the EE Reporting
role via a dedicated endpoint (not built in Phase 0).
"""
from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, TimestampMixin, UUIDPKMixin


class EERecord(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "ee_records"
    __table_args__ = {"schema": "ee"}

    # Deliberately NOT a hard FK back to candidates in the public schema — the
    # link is one-directional (candidates.ee_record_id -> here) so scoring code
    # has no path to walk into this table.
    requisition_ref: Mapped[str] = mapped_column(String(64))
    designated_group: Mapped[str | None] = mapped_column(String(32), nullable=True)
    gender: Mapped[str | None] = mapped_column(String(16), nullable=True)
    disability: Mapped[bool | None] = mapped_column(nullable=True)
    nationality: Mapped[str | None] = mapped_column(String(32), nullable=True)
