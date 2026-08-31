"""Phase 0 acceptance harness (README step 8).

Runs the real ingest pipeline over the DHA bundle and compares the candidate
breakdown to ../Screening_Report.md. Run inside the api container:

    docker compose -f docker-compose.yml -f docker-compose.dev.yml \
        exec api python /app/scripts/acceptance_dha.py

Expects the sample files mounted at /data (see docker-compose.dev.yml):
    /data/DHA Technical Agent Job Description.pdf
    /data/R0044794 - DHA Technical Call Centre Agent_*.pdf
"""
from __future__ import annotations

import asyncio
import glob
import sys
import uuid

import yaml

# Import every model module so the metadata is complete (candidates.py has an FK
# into the ee schema but deliberately does not import app.ee — invariant 7).
from app import (  # noqa: F401
    audit, auth, requisitions, rubrics, candidates,
    documents, extractions, assessments, decisions, ee, pipeline,
)
from app.auth import Role, User, hash_password
from app.candidates import Candidate
from app.db import SessionLocal
from app.documents import Document, put_object
from app.extractions import Extraction
from app.rbac import ROLE_HIRING_MANAGER
from app.requisitions import JobSpecDocument, Requisition
from app.rubrics import Rubric
from app.db import utcnow
from workers.ingest import ingest_bundle

DATA = "/data"
JD = f"{DATA}/DHA Technical Agent Job Description.pdf"
BUNDLE = glob.glob(f"{DATA}/R0044794 - DHA Technical Call Centre Agent*.pdf")[0]
RUBRIC_YAML = "/app/config/rubric.dha-consultant.yml"

TOC_TOTAL = 68

# The manual (pymupdf-only) screening could not read these four — image-only
# scans with no text layer. The platform runs them through OCR; all four should
# now come back readable. This is the headline improvement over the manual pass.
MANUAL_UNREADABLE = {"Siyanda Jange", "Precious Nomvula Mhlonga",
                     "Thuso Molete", "Cholofelo Matheatsie"}

# ToC name vs CV-body name divergences the manual run flagged for verification.
MANUAL_NAME_CONCERNS = {"Eshaul Krishnalall", "Millicent melato", "Brian Thato Thato"}


def _reset(db):
    from sqlalchemy import text
    db.execute(text(
        "TRUNCATE extractions, documents, job_spec_documents, candidates, "
        "assessments, human_reviews, decisions, rubrics, requisitions, "
        "audit_events RESTART IDENTITY CASCADE"
    ))
    db.commit()


def setup(db) -> tuple[uuid.UUID, uuid.UUID]:
    hm = db.query(User).filter(User.email == "hm.dha@interfile.co.za").one_or_none()
    if not hm:
        role = db.get(Role, ROLE_HIRING_MANAGER)
        hm = User(email="hm.dha@interfile.co.za", display_name="DHA Hiring Manager",
                  password_hash=hash_password("dev-only"), roles=[role])
        db.add(hm)
        db.flush()

    req = Requisition(reference="R0044794", title="DHA Technical Call Centre Agent",
                      hiring_manager_id=hm.id, status="ingesting")
    db.add(req)
    db.flush()

    with open(JD, "rb") as fh:
        jd_bytes = fh.read()
    jd_key = f"requisitions/{req.id}/job-spec/jd.pdf"
    put_object(jd_key, jd_bytes, "application/pdf")
    db.add(JobSpecDocument(requisition_id=req.id, storage_key=jd_key, filename="jd.pdf"))

    content = yaml.safe_load(open(RUBRIC_YAML, encoding="utf-8"))
    rubric = Rubric(requisition_id=req.id, version=1, status="approved", content=content,
                    created_by=hm.id, approved_by=hm.id, approved_at=utcnow())
    db.add(rubric)
    db.flush()
    req.approved_rubric_id = rubric.id

    with open(BUNDLE, "rb") as fh:
        bundle_bytes = fh.read()
    b_key = f"requisitions/{req.id}/cv-bundle/bundle.pdf"
    put_object(b_key, bundle_bytes, "application/pdf")
    doc = Document(requisition_id=req.id, doc_type="cv_bundle", filename="bundle.pdf",
                   storage_key=b_key, ingest_status="ingesting")
    db.add(doc)
    db.commit()
    return req.id, doc.id


def report(db, req_id):
    cands = db.query(Candidate).filter(Candidate.requisition_id == req_id).all()
    by_name = {c.display_name: c for c in cands}
    by_status: dict[str, list[str]] = {}
    for c in cands:
        by_status.setdefault(c.identity_status, []).append(c.display_name)

    docs = {d.candidate_id: d for d in db.query(Document).filter(Document.doc_type == "cv")}
    exl = {e.candidate_id: e for e in db.query(Extraction)}

    print(f"\n{'='*72}\nDHA bundle ingest — {len(cands)} candidates\n{'='*72}")
    for status, names in sorted(by_status.items()):
        print(f"\n{status}  ({len(names)})")
        for n in sorted(names):
            c = by_name[n]
            d = docs.get(c.id)
            conf = f"ocr {d.ocr_confidence}" if d and d.ocr_confidence is not None else "text"
            print(f"    {n:42} {conf}")

    ok = True
    def check(label, cond, detail=""):
        nonlocal ok
        ok = ok and cond
        print(f"  [{'PASS' if cond else 'FAIL'}] {label}" + (f"  {detail}" if detail and not cond else ""))

    print(f"\n{'-'*72}\nacceptance checks\n{'-'*72}")
    check(f"{TOC_TOTAL} candidates from the Table of Contents", len(cands) == TOC_TOTAL,
          f"got {len(cands)}")

    dropped = [c.display_name for c in cands if c.id not in exl and c.identity_status != "unreadable"]
    check("no readable candidate dropped without an extraction", not dropped, f"dropped {dropped}")

    ocr_recovered = [n for n in MANUAL_UNREADABLE
                     if n in by_name and by_name[n].id in exl
                     and len(str(exl[by_name[n].id].data)) > 200
                     and by_name[n].identity_status != "unreadable"]
    check("OCR recovered all 4 CVs the manual run could not read",
          set(ocr_recovered) == MANUAL_UNREADABLE,
          f"recovered {sorted(ocr_recovered)}")

    non_resolved = {n for k, v in by_status.items() if k != "resolved" for n in v}
    check("the 3 manual name concerns are flagged for confirmation",
          MANUAL_NAME_CONCERNS <= non_resolved,
          f"missing {sorted(MANUAL_NAME_CONCERNS - non_resolved)}")

    print(f"\n  cv_profile extractions written: {len(exl)} / {len(cands)}")
    print(f"  flagged for manual review: {len(non_resolved)}  "
          f"({', '.join(sorted(non_resolved))})")
    print(f"\n{'='*72}\n{'ACCEPTANCE: PASS' if ok else 'ACCEPTANCE: FAIL — see above'}\n{'='*72}")
    return ok


def main():
    db = SessionLocal()
    try:
        _reset(db)
        req_id, doc_id = setup(db)
        print(f"ingesting {BUNDLE.split('/')[-1]} ...")
        asyncio.run(ingest_bundle({}, str(req_id), str(doc_id)))
        db.expire_all()
        ok = report(db, req_id)
    finally:
        db.close()
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
