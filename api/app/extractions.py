"""Extraction — structured output from one Document, with provenance.

The `data` shape depends on `kind`:
  - "cv_profile"      : {contact, education[], work_history[], skills[], certs[], location, ...}
  - "oad_report"      : see platform/docs/oad-parsing.md
  - "transcript_evidence" : [{quote, competency, stance: corroborated|extended|contradicted, ...}]

Every extracted field should carry a `provenance` entry: {document_id, page, span}.
"""
from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, String, Boolean
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, TimestampMixin, UUIDPKMixin


class Extraction(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "extractions"
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id"), index=True)
    candidate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("candidates.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(24), default="ok")  # ok | partial | failed
    ocr_used: Mapped[bool] = mapped_column(Boolean, default=False)
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
    provenance: Mapped[list] = mapped_column(JSONB, default=list)
