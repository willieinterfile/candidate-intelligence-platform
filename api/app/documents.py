from __future__ import annotations

import uuid
from functools import lru_cache

import boto3
from botocore.config import Config as BotoConfig
from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import ForeignKey, String, Integer, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.audit import record
from app.auth import Principal
from app.config import settings
from app.db import Base, TimestampMixin, UUIDPKMixin
from app.deps import get_db, require
from app.rbac import DOCUMENT_UPLOAD, REQUISITION_READ
from app.requisitions import JobSpecDocument, Requisition, load_requisition

DOCUMENT_TYPES = ("cv", "cv_bundle", "transcript_r1", "transcript_r2", "oad", "reference")


# --- storage (S3 API -> MinIO now, Azure Blob shim later) ----------------

@lru_cache
def s3():
    client = boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        region_name=settings.s3_region,
        config=BotoConfig(signature_version="s3v4", s3={"addressing_style": "path"}),
    )
    try:
        client.head_bucket(Bucket=settings.s3_bucket)
    except Exception:
        client.create_bucket(Bucket=settings.s3_bucket)
    return client


def put_object(key: str, data: bytes, content_type: str) -> None:
    s3().put_object(Bucket=settings.s3_bucket, Key=key, Body=data, ContentType=content_type)


def get_object(key: str) -> bytes:
    return s3().get_object(Bucket=settings.s3_bucket, Key=key)["Body"].read()


def delete_object(key: str) -> None:
    s3().delete_object(Bucket=settings.s3_bucket, Key=key)


# --- model ---------------------------------------------------------------

class Document(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "documents"
    requisition_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("requisitions.id"), index=True)
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("candidates.id"), nullable=True, index=True)
    doc_type: Mapped[str] = mapped_column(String(24))
    filename: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(String(255))
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ocr_confidence: Mapped[int | None] = mapped_column(Integer, nullable=True)   # 0-100, null = not OCR'd
    ingest_status: Mapped[str] = mapped_column(String(24), default="uploaded")  # uploaded|ingesting|ok|needs_manual_review
    retention_class: Mapped[str] = mapped_column(String(48), default="unsuccessful_candidate_documents")


# --- routes ------------------------------------------------------------

router = APIRouter(prefix="/requisitions/{req_id}/documents", tags=["documents"])


class DocumentOut(BaseModel):
    id: uuid.UUID
    doc_type: str
    filename: str
    candidate_id: uuid.UUID | None
    ingest_status: str
    ocr_confidence: int | None
    model_config = {"from_attributes": True}


@router.post("/job-spec", status_code=201)
async def upload_job_spec(req_id: uuid.UUID, file: UploadFile = File(...),
                          db: Session = Depends(get_db),
                          principal: Principal = Depends(require(DOCUMENT_UPLOAD))):
    req: Requisition = load_requisition(req_id, db, principal)
    data = await file.read()
    key = f"requisitions/{req_id}/job-spec/{file.filename}"
    put_object(key, data, file.content_type or "application/pdf")
    spec = JobSpecDocument(requisition_id=req_id, storage_key=key, filename=file.filename or "spec.pdf")
    db.add(spec)
    db.flush()
    record(db, action="document.upload", actor_type="user", actor_id=principal.user_id,
           entity_type="job_spec_document", entity_id=spec.id, detail=file.filename)
    db.commit()
    return {"id": spec.id, "storage_key": key,
            "next": f"POST /requisitions/{req_id}/rubric  (parse + edit), then /rubric/approve"}


@router.post("/cv-bundle", status_code=202)
async def upload_cv_bundle(req_id: uuid.UUID, file: UploadFile = File(...),
                           db: Session = Depends(get_db),
                           principal: Principal = Depends(require(DOCUMENT_UPLOAD))):
    """Upload the combined CV PDF. Enqueues the ingest worker: split by contents
    page -> OCR scanned pages -> extract profile -> resolve identities. Anything
    unreadable or ambiguous lands in the manual-review queue, never dropped."""
    req: Requisition = load_requisition(req_id, db, principal)
    if file.content_type not in ("application/pdf", "application/octet-stream"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Expected a PDF.")
    data = await file.read()
    key = f"requisitions/{req_id}/cv-bundle/{file.filename}"
    put_object(key, data, "application/pdf")
    doc = Document(requisition_id=req_id, doc_type="cv_bundle", filename=file.filename or "bundle.pdf",
                   storage_key=key, ingest_status="ingesting")
    db.add(doc)
    req.status = "ingesting"
    db.flush()
    record(db, action="document.upload", actor_type="user", actor_id=principal.user_id,
           entity_type="document", entity_id=doc.id, detail="cv_bundle")
    db.commit()

    from app.pipeline import enqueue
    job = await enqueue("ingest_bundle", str(req_id), str(doc.id))
    return {"document_id": doc.id, "job_id": job, "status": "ingesting"}


@router.get("", response_model=list[DocumentOut])
def list_documents(req_id: uuid.UUID, db: Session = Depends(get_db),
                   principal: Principal = Depends(require(REQUISITION_READ))):
    load_requisition(req_id, db, principal)
    return list(db.scalars(select(Document).where(Document.requisition_id == req_id)))


def _media_type(filename: str) -> str:
    return "application/pdf" if filename.lower().endswith(".pdf") else "application/octet-stream"


def _stream(key: str, filename: str) -> Response:
    return Response(
        content=get_object(key),
        media_type=_media_type(filename),
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


@router.get("/job-spec/content")
def download_job_spec(req_id: uuid.UUID, db: Session = Depends(get_db),
                      principal: Principal = Depends(require(REQUISITION_READ))):
    """The latest job spec PDF for the requisition (the rubric-review screen shows it)."""
    load_requisition(req_id, db, principal)
    spec = db.scalar(select(JobSpecDocument).where(JobSpecDocument.requisition_id == req_id)
                     .order_by(JobSpecDocument.created_at.desc()))
    if not spec:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No job spec uploaded.")
    return _stream(spec.storage_key, spec.filename)


@router.get("/{doc_id}/content")
def download_document(req_id: uuid.UUID, doc_id: uuid.UUID, db: Session = Depends(get_db),
                      principal: Principal = Depends(require(REQUISITION_READ))):
    """Stream a stored document (CV, transcript, OAD, …) back to the caller."""
    load_requisition(req_id, db, principal)
    doc = db.get(Document, doc_id)
    if not doc or doc.requisition_id != req_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found.")
    return _stream(doc.storage_key, doc.filename)
