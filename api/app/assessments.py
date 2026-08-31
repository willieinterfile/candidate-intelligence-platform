"""Assessment — APPEND-ONLY. A new view of a candidate is a new row that points
back at the one it supersedes. Never an UPDATE.

HumanReview records every override a person makes on an assessment, with a reason.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import ForeignKey, String, Numeric, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.audit import record
from app.auth import Principal
from app.candidates import Candidate
from app.db import Base, TimestampMixin, UUIDPKMixin
from app.deps import get_db, require
from app.rbac import ASSESSMENT_READ, REVIEW_OVERRIDE
from app.requisitions import load_requisition

STAGES = ("sift", "interview_r1", "interview_r2", "oad", "holistic")


class Assessment(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "assessments"
    requisition_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("requisitions.id"), index=True)
    candidate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("candidates.id"), index=True)
    stage: Mapped[str] = mapped_column(String(16), index=True)
    rubric_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("rubrics.id"))
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assessments.id"), nullable=True)

    # gateway/schemas.py :: SiftAssessment (and later HolisticAssessment)
    mandatory_checks: Mapped[list] = mapped_column(JSONB, default=list)   # [{requirement, verdict, evidence_refs}]
    criterion_scores: Mapped[list] = mapped_column(JSONB, default=list)   # [{criterion, score, confidence, evidence_refs}]
    weighted_score: Mapped[float | None] = mapped_column(Numeric(4, 2), nullable=True)
    band: Mapped[str | None] = mapped_column(String(24), nullable=True)   # advance|borderline|do_not_advance|manual_review
    summary: Mapped[str | None] = mapped_column(String, nullable=True)

    model_id: Mapped[str] = mapped_column(String(64))
    prompt_version: Mapped[str] = mapped_column(String(32))


class HumanReview(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "human_reviews"
    assessment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assessments.id"), index=True)
    reviewer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(16))          # accept | override
    field: Mapped[str | None] = mapped_column(String(64), nullable=True)
    old_value: Mapped[str | None] = mapped_column(String, nullable=True)
    new_value: Mapped[str | None] = mapped_column(String, nullable=True)
    reason: Mapped[str] = mapped_column(String)


# --- routes ------------------------------------------------------------

router = APIRouter(prefix="/requisitions/{req_id}", tags=["assessments"])


class AssessmentOut(BaseModel):
    id: uuid.UUID
    candidate_id: uuid.UUID
    stage: str
    weighted_score: float | None
    band: str | None
    summary: str | None
    mandatory_checks: list
    criterion_scores: list
    prompt_version: str
    model_id: str
    supersedes_id: uuid.UUID | None
    model_config = {"from_attributes": True}


class ReviewIn(BaseModel):
    action: str  # accept | override
    field: str | None = None
    new_value: str | None = None
    reason: str


@router.get("/assessments", response_model=list[AssessmentOut])
def list_assessments(req_id: uuid.UUID, stage: str | None = None,
                     db: Session = Depends(get_db),
                     principal: Principal = Depends(require(ASSESSMENT_READ))):
    load_requisition(req_id, db, principal)
    q = select(Assessment).where(Assessment.requisition_id == req_id)
    if stage:
        q = q.where(Assessment.stage == stage)
    return list(db.scalars(q.order_by(Assessment.created_at.desc())))


# --- ranked shortlist ------------------------------------------------------

# Worst-to-best is the inverse; lower sorts first (better).
_BAND_ORDER = {"advance": 0, "borderline": 1, "manual_review": 2, "do_not_advance": 3}


class ShortlistRow(BaseModel):
    candidate_id: uuid.UUID
    display_name: str
    external_ref: str | None
    band: str | None                 # None = resolved but not yet scored
    weighted_score: float | None
    summary: str | None
    assessment_id: uuid.UUID | None
    mandatory_checks: list           # each carries its own evidence_refs
    criterion_scores: list           # each carries its own evidence_refs
    scored_at: datetime | None


@router.get("/shortlist", response_model=list[ShortlistRow])
def shortlist(req_id: uuid.UUID, stage: str = "sift", db: Session = Depends(get_db),
              principal: Principal = Depends(require(ASSESSMENT_READ))):
    """Every resolved candidate with their latest assessment at ``stage``, ranked
    best band first then weighted score. Each row carries the cited evidence
    inline. Advisory — the hiring manager confirms the shortlist via a decision.

    Bumps the requisition to ``shortlist_review`` once every resolved candidate
    has been scored.
    """
    req = load_requisition(req_id, db, principal)

    candidates = list(db.scalars(select(Candidate).where(
        Candidate.requisition_id == req_id,
        Candidate.identity_status == "resolved",
        Candidate.outcome != "not_hired",
    )))

    latest: dict[uuid.UUID, Assessment] = {}
    for a in db.scalars(select(Assessment).where(
        Assessment.requisition_id == req_id, Assessment.stage == stage,
    ).order_by(Assessment.created_at)):
        latest[a.candidate_id] = a   # ordered ascending -> last write wins = most recent

    rows: list[ShortlistRow] = []
    for c in candidates:
        a = latest.get(c.id)
        rows.append(ShortlistRow(
            candidate_id=c.id, display_name=c.display_name, external_ref=c.external_ref,
            band=a.band if a else None,
            weighted_score=float(a.weighted_score) if a and a.weighted_score is not None else None,
            summary=a.summary if a else None,
            assessment_id=a.id if a else None,
            mandatory_checks=a.mandatory_checks if a else [],
            criterion_scores=a.criterion_scores if a else [],
            scored_at=a.created_at if a else None,
        ))

    rows.sort(key=lambda r: (_BAND_ORDER.get(r.band or "", 9),
                             -(r.weighted_score or 0.0), r.display_name.lower()))

    if candidates and req.status == "scoring" and all(c.id in latest for c in candidates):
        req.status = "shortlist_review"
        db.commit()

    return rows


# --- requisition summary (dashboard header) -------------------------------

class RequisitionSummary(BaseModel):
    id: uuid.UUID
    reference: str
    title: str
    status: str
    approved_rubric_id: uuid.UUID | None
    candidates_total: int
    resolved: int
    in_manual_queue: int
    scored: int                       # resolved candidates with a latest sift assessment
    band_breakdown: dict[str, int]    # {advance: n, borderline: n, ...} over latest sift assessments
    documents: dict[str, int]         # {cv: n, cv_bundle: 1, transcript_r1: n, ...}


@router.get("/summary", response_model=RequisitionSummary)
def requisition_summary(req_id: uuid.UUID, db: Session = Depends(get_db),
                        principal: Principal = Depends(require(ASSESSMENT_READ))):
    from collections import Counter

    from app.documents import Document

    req = load_requisition(req_id, db, principal)
    cands = list(db.scalars(select(Candidate).where(Candidate.requisition_id == req_id)))
    resolved = [c for c in cands if c.identity_status == "resolved" and c.outcome != "not_hired"]
    queue = [c for c in cands if c.identity_status != "resolved" and c.outcome != "not_hired"]

    latest: dict[uuid.UUID, str | None] = {}
    for a in db.scalars(select(Assessment).where(
        Assessment.requisition_id == req_id, Assessment.stage == "sift",
    ).order_by(Assessment.created_at)):
        latest[a.candidate_id] = a.band

    bands = Counter(latest.get(c.id) or "unscored" for c in resolved)
    docs = Counter(db.scalars(
        select(Document.doc_type).where(Document.requisition_id == req_id)
    ))

    return RequisitionSummary(
        id=req.id, reference=req.reference, title=req.title, status=req.status,
        approved_rubric_id=req.approved_rubric_id,
        candidates_total=len(cands), resolved=len(resolved), in_manual_queue=len(queue),
        scored=sum(1 for c in resolved if c.id in latest),
        band_breakdown=dict(bands), documents=dict(docs),
    )


@router.post("/assessments/{assessment_id}/review", status_code=201)
def review_assessment(req_id: uuid.UUID, assessment_id: uuid.UUID, body: ReviewIn,
                      db: Session = Depends(get_db),
                      principal: Principal = Depends(require(REVIEW_OVERRIDE))):
    load_requisition(req_id, db, principal)
    a = db.get(Assessment, assessment_id)
    if not a or a.requisition_id != req_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Assessment not found.")
    if body.action not in ("accept", "override"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "action must be accept | override")
    old = None
    if body.action == "override" and body.field == "band":
        old, a.band = a.band, body.new_value   # NOTE: overrides on band/summary only; scores stay as scored
    hr = HumanReview(assessment_id=a.id, reviewer_id=principal.user_id, action=body.action,
                     field=body.field, old_value=old, new_value=body.new_value, reason=body.reason)
    db.add(hr)
    db.flush()
    record(db, action=f"review.{body.action}", actor_type="user", actor_id=principal.user_id,
           entity_type="assessment", entity_id=a.id, detail=body.reason[:200])
    db.commit()
    return {"id": hr.id}
