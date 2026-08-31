"""Rubric — versioned. ``approve`` is the hiring-manager human checkpoint that
gates all scoring. An approved rubric is frozen; an edit forks a new version.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import ForeignKey, Integer, String, DateTime, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.audit import record
from app.auth import Principal
from app.db import Base, TimestampMixin, UUIDPKMixin, utcnow
from app.deps import get_db, require
from app.rbac import RUBRIC_APPROVE, RUBRIC_EDIT
from app.requisitions import Requisition, load_requisition

RUBRIC_STATUSES = ("draft", "approved", "superseded")


class Rubric(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "rubrics"
    requisition_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("requisitions.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="draft")

    # Parsed from the job spec, edited by the hiring manager. Shape matches
    # config/rubric.dha-consultant.yml: {mandatory: [...], criteria: [...],
    # oad_mapping: {...}, bands: {...}}
    content: Mapped[dict] = mapped_column(JSONB, default=dict)

    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


router = APIRouter(prefix="/requisitions/{req_id}/rubric", tags=["rubric"])


class RubricOut(BaseModel):
    id: uuid.UUID
    version: int
    status: str
    content: dict
    approved_by: uuid.UUID | None
    approved_at: datetime | None
    model_config = {"from_attributes": True}


class RubricContentIn(BaseModel):
    content: dict


def _current(db: Session, req_id: uuid.UUID) -> Rubric | None:
    return db.scalar(
        select(Rubric).where(Rubric.requisition_id == req_id)
        .order_by(Rubric.version.desc()).limit(1)
    )


@router.get("", response_model=RubricOut)
def get_rubric(req_id: uuid.UUID, db: Session = Depends(get_db),
               principal: Principal = Depends(require("requisition.read"))):
    load_requisition(req_id, db, principal)
    rubric = _current(db, req_id)
    if not rubric:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No rubric yet — parse the job spec first.")
    return rubric


@router.put("", response_model=RubricOut)
def edit_rubric(req_id: uuid.UUID, body: RubricContentIn, db: Session = Depends(get_db),
                principal: Principal = Depends(require(RUBRIC_EDIT))):
    """Edit the draft. If the current version is already approved, fork a new draft."""
    load_requisition(req_id, db, principal)
    current = _current(db, req_id)
    if current and current.status == "approved":
        current.status = "superseded"
        rubric = Rubric(
            requisition_id=req_id, version=current.version + 1, status="draft",
            content=body.content, created_by=principal.user_id,
        )
        db.add(rubric)
    elif current:
        current.content = body.content
        rubric = current
    else:
        rubric = Rubric(requisition_id=req_id, version=1, status="draft",
                        content=body.content, created_by=principal.user_id)
        db.add(rubric)
    db.flush()
    record(db, action="rubric.edit", actor_type="user", actor_id=principal.user_id,
           entity_type="rubric", entity_id=rubric.id, payload=body.content)
    db.commit()
    return rubric


@router.post("/approve", response_model=RubricOut)
def approve_rubric(req_id: uuid.UUID, db: Session = Depends(get_db),
                   principal: Principal = Depends(require(RUBRIC_APPROVE))):
    """HUMAN CHECKPOINT. Only the requisition's hiring manager. Freezes the
    rubric; scoring is blocked until this succeeds."""
    req: Requisition = load_requisition(req_id, db, principal)
    if req.hiring_manager_id != principal.user_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Only the requisition's hiring manager can approve its rubric.")
    rubric = _current(db, req_id)
    if not rubric:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No rubric to approve.")
    if rubric.status == "approved":
        return rubric
    rubric.status = "approved"
    rubric.approved_by = principal.user_id
    rubric.approved_at = utcnow()
    req.approved_rubric_id = rubric.id
    if req.status in ("draft", "rubric_review"):
        req.status = "scoring"
    record(db, action="rubric.approve", actor_type="user", actor_id=principal.user_id,
           entity_type="rubric", entity_id=rubric.id, payload=rubric.content,
           detail=f"v{rubric.version} approved for {req.reference}")
    db.commit()
    return rubric
