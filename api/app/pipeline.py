"""Pipeline orchestration endpoints + the arq enqueue helper.

Flow:  upload job spec -> POST /rubric/parse  -> hiring manager edits -> /rubric/approve
       upload cv-bundle -> ingest worker (auto)
       POST /pipeline/sift -> evaluate worker per candidate -> assessments
       hiring manager confirms shortlist -> POST /decisions
"""
from __future__ import annotations

import uuid

from arq import create_pool
from arq.connections import RedisSettings
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record
from app.auth import Principal
from app.config import settings
from app.candidates import Candidate
from app.deps import get_db, require
from app.rbac import PIPELINE_RUN, RUBRIC_EDIT
from app.requisitions import JobSpecDocument, Requisition, load_requisition
from app.rubrics import Rubric

_pool = None


async def enqueue(fn: str, *args) -> str:
    global _pool
    if _pool is None:
        _pool = await create_pool(RedisSettings.from_dsn(settings.redis_url))
    job = await _pool.enqueue_job(fn, *args)
    return job.job_id if job else "unknown"


router = APIRouter(prefix="/requisitions/{req_id}", tags=["pipeline"])


@router.post("/rubric/parse", status_code=202)
async def parse_job_spec(req_id: uuid.UUID, db: Session = Depends(get_db),
                         principal: Principal = Depends(require(RUBRIC_EDIT))):
    """Enqueue: read the job spec -> draft a Rubric (mandatory + weighted criteria).
    The draft then needs the hiring manager to edit and approve it."""
    req: Requisition = load_requisition(req_id, db, principal)
    spec = db.scalar(select(JobSpecDocument).where(JobSpecDocument.requisition_id == req_id)
                     .order_by(JobSpecDocument.created_at.desc()))
    if not spec:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Upload a job spec first.")
    req.status = "rubric_review"
    db.commit()
    job = await enqueue("parse_job_spec", str(req_id), str(spec.id))
    return {"job_id": job, "next": f"GET /requisitions/{req_id}/rubric to review the draft"}


@router.post("/pipeline/sift", status_code=202)
async def run_sift(req_id: uuid.UUID, db: Session = Depends(get_db),
                   principal: Principal = Depends(require(PIPELINE_RUN))):
    """Blind-score every resolved candidate against the APPROVED rubric.
    Blocked until a rubric is approved (invariant 6)."""
    req: Requisition = load_requisition(req_id, db, principal)
    rubric = db.get(Rubric, req.approved_rubric_id) if req.approved_rubric_id else None
    if not rubric or rubric.status != "approved":
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "No approved rubric. The hiring manager must approve the rubric before scoring.")
    candidates = list(db.scalars(
        select(Candidate).where(Candidate.requisition_id == req_id,
                                Candidate.identity_status == "resolved")
    ))
    if not candidates:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "No resolved candidates. Ingest the CV bundle and clear the manual queue first.")
    req.status = "scoring"
    record(db, action="pipeline.sift.start", actor_type="user", actor_id=principal.user_id,
           entity_type="requisition", entity_id=req_id,
           detail=f"{len(candidates)} candidates, rubric v{rubric.version}")
    db.commit()

    job_ids = []
    for c in candidates:
        job_ids.append(await enqueue("evaluate_candidate", str(c.id), str(rubric.id), "sift"))
    return {"enqueued": len(job_ids), "job_ids": job_ids}
