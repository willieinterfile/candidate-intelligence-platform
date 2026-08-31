"""Decision — a person advancing or rejecting candidates at a stage, with the
rationale they adopt. This is the record that makes a rejection defensible.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import ForeignKey, String, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.audit import record
from app.auth import Principal
from app.candidates import Candidate
from app.db import Base, TimestampMixin, UUIDPKMixin
from app.deps import get_db, require
from app.rbac import DECISION_RECORD, REQUISITION_READ
from app.requisitions import load_requisition

# A decision at one of these stages is terminal — advancing means an offer.
_FINAL_STAGES = ("hire", "offer", "final", "holistic")


class Decision(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "decisions"
    requisition_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("requisitions.id"), index=True)
    stage: Mapped[str] = mapped_column(String(16))
    advanced: Mapped[list] = mapped_column(JSONB, default=list)   # [candidate_id, ...]
    rejected: Mapped[list] = mapped_column(JSONB, default=list)
    decided_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    rationale: Mapped[str] = mapped_column(String)


router = APIRouter(prefix="/requisitions/{req_id}/decisions", tags=["decisions"])


class DecisionIn(BaseModel):
    stage: str
    advanced: list[uuid.UUID]
    rejected: list[uuid.UUID]
    rationale: str


class DecisionOut(BaseModel):
    id: uuid.UUID
    stage: str
    advanced: list[uuid.UUID]
    rejected: list[uuid.UUID]
    decided_by: uuid.UUID
    rationale: str
    model_config = {"from_attributes": True}


@router.post("", response_model=DecisionOut, status_code=201)
def record_decision(req_id: uuid.UUID, body: DecisionIn, db: Session = Depends(get_db),
                    principal: Principal = Depends(require(DECISION_RECORD))):
    req = load_requisition(req_id, db, principal)
    if not body.rationale.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A rationale is required.")
    d = Decision(
        requisition_id=req_id, stage=body.stage,
        advanced=[str(x) for x in body.advanced], rejected=[str(x) for x in body.rejected],
        decided_by=principal.user_id, rationale=body.rationale,
    )
    db.add(d)

    final = body.stage in _FINAL_STAGES
    for cid in body.rejected:
        c = db.get(Candidate, cid)
        if c and c.requisition_id == req_id:
            c.outcome = "not_hired"
    for cid in body.advanced:
        c = db.get(Candidate, cid)
        if c and c.requisition_id == req_id and final:
            c.outcome = "hired"

    if final or not body.advanced:
        req.status = "closed"
    elif req.status in ("scoring", "shortlist_review"):
        req.status = "in_interviews"

    db.flush()
    record(db, action="decision.record", actor_type="user", actor_id=principal.user_id,
           entity_type="decision", entity_id=d.id,
           detail=f"{body.stage}: +{len(body.advanced)} / -{len(body.rejected)} -> req {req.status}")
    db.commit()
    return d


@router.get("", response_model=list[DecisionOut])
def list_decisions(req_id: uuid.UUID, db: Session = Depends(get_db),
                   principal: Principal = Depends(require(REQUISITION_READ))):
    load_requisition(req_id, db, principal)
    return list(db.scalars(select(Decision).where(Decision.requisition_id == req_id)))
