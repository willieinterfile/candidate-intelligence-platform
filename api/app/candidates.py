from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import ForeignKey, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.audit import AuditEvent, record
from app.auth import Principal
from app.db import Base, TimestampMixin, UUIDPKMixin
from app.deps import get_db, require
from app.extractions import Extraction
from app.rbac import MANUAL_QUEUE_RESOLVE, REQUISITION_READ
from app.requisitions import load_requisition

# resolved          -> matched to the contents list with confidence; sift scores it
# needs_confirmation-> ambiguous name / possible duplicate / thin profile, in the manual queue
# unreadable        -> image-only scan, no text even after OCR
# duplicate         -> a reviewer merged this entry into another candidate
IDENTITY_STATUSES = ("resolved", "needs_confirmation", "unreadable", "duplicate")


class Candidate(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "candidates"
    requisition_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("requisitions.id"), index=True)
    display_name: Mapped[str] = mapped_column(String(200))
    external_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)  # e.g. "C01102638"
    identity_status: Mapped[str] = mapped_column(String(24), default="resolved")
    outcome: Mapped[str] = mapped_column(String(16), default="in_pipeline")  # in_pipeline|not_hired|hired
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("candidates.id"), nullable=True  # set when identity_status == "duplicate"
    )
    ee_record_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ee.ee_records.id"), nullable=True
    )


router = APIRouter(prefix="/requisitions/{req_id}/candidates", tags=["candidates"])


class CandidateOut(BaseModel):
    id: uuid.UUID
    display_name: str
    external_ref: str | None
    identity_status: str
    outcome: str
    merged_into_id: uuid.UUID | None
    model_config = {"from_attributes": True}


@router.get("", response_model=list[CandidateOut])
def list_candidates(req_id: uuid.UUID, db: Session = Depends(get_db),
                    principal: Principal = Depends(require(REQUISITION_READ))):
    load_requisition(req_id, db, principal)
    return list(db.scalars(select(Candidate).where(Candidate.requisition_id == req_id)))


# --- manual review queue ---------------------------------------------------

class QueueItemOut(BaseModel):
    id: uuid.UUID
    display_name: str
    external_ref: str | None
    identity_status: str
    reason: str | None            # latest ingest.manual_review audit detail
    has_extraction: bool          # False for image-only scans — sift has nothing to read
    model_config = {"from_attributes": True}


class ResolveIn(BaseModel):
    action: Literal["confirm", "duplicate", "reject"]
    display_name: str | None = None      # confirm: corrected name, if any
    external_ref: str | None = None      # confirm: corrected reference, if any
    merged_into_id: uuid.UUID | None = None   # duplicate: the candidate this one folds into
    reason: str


@router.get("/queue", response_model=list[QueueItemOut])
def manual_queue(req_id: uuid.UUID, db: Session = Depends(get_db),
                 principal: Principal = Depends(require(REQUISITION_READ))):
    """Candidates ingest could not resolve on its own — never dropped, always
    surfaced here for a person to confirm, merge or reject."""
    load_requisition(req_id, db, principal)
    cands = list(db.scalars(select(Candidate).where(
        Candidate.requisition_id == req_id,
        Candidate.identity_status != "resolved",
        Candidate.outcome != "not_hired",
    )))
    ids = [str(c.id) for c in cands]
    if not ids:
        return []

    reason_by_id: dict[str, str | None] = {}
    for ev in db.scalars(select(AuditEvent).where(
        AuditEvent.action == "ingest.manual_review",
        AuditEvent.entity_type == "candidate",
        AuditEvent.entity_id.in_(ids),
    ).order_by(AuditEvent.created_at)):
        reason_by_id[ev.entity_id] = ev.detail   # keep the most recent

    with_extraction = set(db.scalars(select(Extraction.candidate_id).where(
        Extraction.candidate_id.in_([c.id for c in cands])
    )))

    return [
        QueueItemOut(
            id=c.id, display_name=c.display_name, external_ref=c.external_ref,
            identity_status=c.identity_status, reason=reason_by_id.get(str(c.id)),
            has_extraction=c.id in with_extraction,
        )
        for c in cands
    ]


@router.post("/{candidate_id}/resolve", response_model=CandidateOut)
def resolve_candidate(req_id: uuid.UUID, candidate_id: uuid.UUID, body: ResolveIn,
                      db: Session = Depends(get_db),
                      principal: Principal = Depends(require(MANUAL_QUEUE_RESOLVE))):
    """A person clears one queue item:

    - ``confirm``   the entry is a distinct, correctly-identified candidate
                    (optionally with a corrected name / ref) -> ``resolved``,
                    so the next sift run scores it.
    - ``duplicate`` the entry is the same person as ``merged_into_id`` -> folded
                    in, removed from scoring.
    - ``reject``    not a usable application -> ``outcome = not_hired``.
    """
    load_requisition(req_id, db, principal)
    cand = db.get(Candidate, candidate_id)
    if not cand or cand.requisition_id != req_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Candidate not found.")
    if cand.identity_status == "resolved" and cand.outcome != "not_hired":
        raise HTTPException(status.HTTP_409_CONFLICT, "Candidate is not in the manual queue.")
    if not body.reason.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A reason is required.")

    if body.action == "confirm":
        if body.display_name and body.display_name.strip():
            cand.display_name = body.display_name.strip()
        if body.external_ref is not None:
            cand.external_ref = body.external_ref.strip() or None
        cand.identity_status = "resolved"
        cand.merged_into_id = None
    elif body.action == "duplicate":
        if not body.merged_into_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                "merged_into_id is required to mark a duplicate.")
        if body.merged_into_id == cand.id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                "A candidate cannot be a duplicate of itself.")
        target = db.get(Candidate, body.merged_into_id)
        if not target or target.requisition_id != req_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                "merged_into_id must be another candidate on this requisition.")
        cand.identity_status = "duplicate"
        cand.merged_into_id = target.id
        cand.outcome = "not_hired"
    else:  # reject
        cand.outcome = "not_hired"

    record(db, action=f"manual_queue.{body.action}", actor_type="user", actor_id=principal.user_id,
           entity_type="candidate", entity_id=cand.id, detail=body.reason[:200])
    db.commit()
    return cand
