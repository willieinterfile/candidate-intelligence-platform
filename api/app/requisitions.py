from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import ForeignKey, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.audit import record
from app.auth import Principal
from app.db import Base, TimestampMixin, UUIDPKMixin
from app.deps import get_db, get_principal, require
from app.rbac import (
    REQUISITION_CREATE, REQUISITION_READ,
    ROLE_AUDITOR, ROLE_HR_ADMIN, ROLE_RECRUITER,
)

_ALL_REQUISITIONS_ROLES = {ROLE_RECRUITER, ROLE_HR_ADMIN, ROLE_AUDITOR}

STATUSES = ("draft", "ingesting", "rubric_review", "scoring", "shortlist_review", "in_interviews", "closed")


class Requisition(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "requisitions"
    reference: Mapped[str] = mapped_column(String(64), index=True)     # e.g. "R0044794"
    title: Mapped[str] = mapped_column(String(200))
    hiring_manager_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    status: Mapped[str] = mapped_column(String(24), default="draft")
    approved_rubric_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("rubrics.id", use_alter=True, name="fk_req_approved_rubric"), nullable=True
    )


class JobSpecDocument(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "job_spec_documents"
    requisition_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("requisitions.id"), index=True)
    storage_key: Mapped[str] = mapped_column(String(255))
    filename: Mapped[str] = mapped_column(String(255))
    extracted_text: Mapped[str | None] = mapped_column(String, nullable=True)


# --- routes -------------------------------------------------------------

router = APIRouter(prefix="/requisitions", tags=["requisitions"])


class RequisitionIn(BaseModel):
    reference: str
    title: str


class RequisitionOut(BaseModel):
    id: uuid.UUID
    reference: str
    title: str
    hiring_manager_id: uuid.UUID
    status: str
    approved_rubric_id: uuid.UUID | None

    model_config = {"from_attributes": True}


def _visible(principal: Principal):
    q = select(Requisition)
    if principal.roles & _ALL_REQUISITIONS_ROLES:
        return q
    return q.where(Requisition.hiring_manager_id == principal.user_id)  # hiring managers: own only


def load_requisition(req_id: uuid.UUID, db: Session, principal: Principal) -> Requisition:
    req = db.get(Requisition, req_id)
    if not req:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Requisition not found.")
    if not (principal.roles & _ALL_REQUISITIONS_ROLES) and req.hiring_manager_id != principal.user_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not your requisition.")
    return req


@router.post("", response_model=RequisitionOut, status_code=201)
def create_requisition(
    body: RequisitionIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require(REQUISITION_CREATE)),
):
    req = Requisition(
        reference=body.reference, title=body.title, hiring_manager_id=principal.user_id,
    )
    db.add(req)
    db.flush()
    record(db, action="requisition.create", actor_type="user", actor_id=principal.user_id,
           entity_type="requisition", entity_id=req.id)
    db.commit()
    return req


@router.get("", response_model=list[RequisitionOut])
def list_requisitions(
    db: Session = Depends(get_db),
    principal: Principal = Depends(require(REQUISITION_READ)),
):
    return list(db.scalars(_visible(principal)))


@router.get("/{req_id}", response_model=RequisitionOut)
def get_requisition(
    req_id: uuid.UUID,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require(REQUISITION_READ)),
):
    return load_requisition(req_id, db, principal)
