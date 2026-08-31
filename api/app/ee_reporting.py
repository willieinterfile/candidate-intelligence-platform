"""Employment Equity reporting + adverse-impact monitoring.

╔══════════════════════════════════════════════════════════════════════════╗
║  This is the ONE place the segregated `ee` store is read for reporting.   ║
║  It MAY import app.ee — it is not scoring / ranking code (invariant 7 is  ║
║  about keeping EE data out of a decision, not out of a monitoring          ║
║  report). Nothing that scores, ranks or filters candidates may import     ║
║  THIS module.                                                             ║
╚══════════════════════════════════════════════════════════════════════════╝

`ee_reporting` role -> GET /ee/records (the raw store, no scores).
`hr_admin` (adverse_impact.run) -> GET /requisitions/{id}/adverse-impact: the
four-fifths selection-rate comparison at the sift stage. Advisory only.
"""
from __future__ import annotations

import uuid
from collections import Counter

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.assessments import Assessment
from app.auth import Principal
from app.candidates import Candidate
from app.deps import get_db, require
from app.ee import EERecord
from app.rbac import ADVERSE_IMPACT_RUN, EE_READ
from app.requisitions import load_requisition

router = APIRouter(tags=["ee-reporting"])

_ADVANCED_BANDS = {"advance", "borderline"}
_FOUR_FIFTHS = 0.8
_MIN_GROUP_FOR_RATIO = 5   # don't compute a rate off a handful of people


class EERecordOut(BaseModel):
    id: uuid.UUID
    requisition_ref: str
    designated_group: str | None
    gender: str | None
    disability: bool | None
    nationality: str | None
    model_config = {"from_attributes": True}


@router.get("/ee/records", response_model=list[EERecordOut])
def list_ee_records(requisition_ref: str | None = None, db: Session = Depends(get_db),
                    principal: Principal = Depends(require(EE_READ))):
    """The EE store as held. Deliberately not requisition-scoped through the
    normal RBAC path — the `ee_reporting` role has no `requisition.read`; it
    filters by the `requisition_ref` string the EE record carries."""
    q = select(EERecord)
    if requisition_ref:
        q = q.where(EERecord.requisition_ref == requisition_ref)
    return list(db.scalars(q.order_by(EERecord.created_at)))


class GroupStat(BaseModel):
    group: str
    scored: int
    advanced: int
    selection_rate: float | None
    counted_in_ratio: bool


class AdverseImpactOut(BaseModel):
    requisition_id: uuid.UUID
    stage: str
    basis: str
    groups: list[GroupStat]
    impact_ratio: float | None       # min rate / max rate across counted groups
    four_fifths_flag: bool           # impact_ratio < 0.8
    note: str


@router.get("/requisitions/{req_id}/adverse-impact", response_model=AdverseImpactOut)
def adverse_impact(req_id: uuid.UUID, stage: str = "sift", db: Session = Depends(get_db),
                   principal: Principal = Depends(require(ADVERSE_IMPACT_RUN))):
    load_requisition(req_id, db, principal)

    candidates = list(db.scalars(select(Candidate).where(
        Candidate.requisition_id == req_id,
        Candidate.identity_status == "resolved",
    )))
    group_of_record: dict[uuid.UUID, str] = {}
    ee_ids = [c.ee_record_id for c in candidates if c.ee_record_id]
    if ee_ids:
        for r in db.scalars(select(EERecord).where(EERecord.id.in_(ee_ids))):
            group_of_record[r.id] = r.designated_group or "not_declared"

    latest_band: dict[uuid.UUID, str | None] = {}
    for a in db.scalars(select(Assessment).where(
        Assessment.requisition_id == req_id, Assessment.stage == stage,
    ).order_by(Assessment.created_at)):
        latest_band[a.candidate_id] = a.band

    scored: Counter = Counter()
    advanced: Counter = Counter()
    for c in candidates:
        if c.id not in latest_band:
            continue   # not yet scored — outside the rate
        group = group_of_record.get(c.ee_record_id, "not_declared")
        scored[group] += 1
        if latest_band[c.id] in _ADVANCED_BANDS:
            advanced[group] += 1

    stats: list[GroupStat] = []
    for g in sorted(scored):
        n = scored[g]
        rate = round(advanced[g] / n, 3) if n else None
        counted = g != "not_declared" and n >= _MIN_GROUP_FOR_RATIO
        stats.append(GroupStat(group=g, scored=n, advanced=advanced[g],
                               selection_rate=rate, counted_in_ratio=counted))

    rates = [s.selection_rate for s in stats if s.counted_in_ratio and s.selection_rate is not None]
    impact_ratio = flag = None
    if len(rates) >= 2 and max(rates) > 0:
        impact_ratio = round(min(rates) / max(rates), 3)
        flag = impact_ratio < _FOUR_FIFTHS

    return AdverseImpactOut(
        requisition_id=req_id, stage=stage, basis="designated_group", groups=stats,
        impact_ratio=impact_ratio, four_fifths_flag=bool(flag),
        note=("Advisory. 'advanced' = sift band advance or borderline. Groups with "
              f"fewer than {_MIN_GROUP_FOR_RATIO} scored candidates, and undeclared "
              "candidates, are shown but excluded from the ratio. This monitors the "
              "screening step — it is never itself an input to a decision."),
    )
