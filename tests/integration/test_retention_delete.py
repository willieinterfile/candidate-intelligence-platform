"""workers.retention delete routines against a real schema."""
from __future__ import annotations

import datetime as dt
import os
from decimal import Decimal

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("CIP_TEST_DATABASE_URL"),
                                reason="set CIP_TEST_DATABASE_URL to run")

from app.assessments import Assessment, HumanReview
from app.audit import AuditEvent
from app.candidates import Candidate
from app.extractions import Extraction
from workers import retention

_OLD = dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)
_CUTOFF = dt.datetime(2020, 1, 1, tzinfo=dt.timezone.utc)

_DOC_RULE = {"applies_to": {"document_type": ["cv", "oad"], "candidate_outcome": "not_hired"},
             "then": "delete", "name": "unsuccessful_candidate_documents"}
_DEC_RULE = {"applies_to": {"record_type": ["assessment", "review", "decision", "rubric_version"],
                            "candidate_outcome": "not_hired"},
             "then": "delete", "name": "unsuccessful_candidate_decision_record"}
_AUDIT_RULE = {"applies_to": {"record_type": ["audit_event"]}, "then": "delete", "name": "audit_log"}
_EE_RULE = {"applies_to": {"record_type": ["ee_record"]}, "then": "delete", "name": "ee_data"}


@pytest.fixture
def req(db, make_user, make_requisition):
    hm = make_user("hm@interfile.co.za", "hiring_manager")
    return make_requisition(hm.id)


def _age(db, obj):
    obj.created_at = _OLD
    db.commit()


def test_expire_documents_dry_run_counts_without_deleting(db, req, make_candidate, make_document):
    c = make_candidate(req.id, "Rejected", outcome="not_hired")
    d = make_document(req.id, c.id, doc_type="cv")
    _age(db, d)

    n = retention._expire_documents(db, _DOC_RULE, _CUTOFF, dry_run=True)
    assert n == 1
    assert db.get(type(d), d.id) is not None


def test_expire_documents_removes_row_extraction_and_object(db, req, make_candidate, make_document, monkeypatch):
    deleted: list[str] = []
    monkeypatch.setattr(retention, "delete_object", lambda key: deleted.append(key))

    keep_c = make_candidate(req.id, "Hired", outcome="hired")
    keep_d = make_document(req.id, keep_c.id, doc_type="cv")
    _age(db, keep_d)

    c = make_candidate(req.id, "Rejected", outcome="not_hired")
    d = make_document(req.id, c.id, doc_type="cv")
    db.add(Extraction(document_id=d.id, candidate_id=c.id, kind="cv_profile", data={}, provenance=[]))
    db.commit()
    _age(db, d)
    recent = make_document(req.id, c.id, doc_type="cv")   # not past cutoff

    n = retention._expire_documents(db, _DOC_RULE, _CUTOFF, dry_run=False)
    db.commit()   # run_retention's db_session() commits at the end; mirror that
    assert n == 1
    assert deleted == [d.storage_key]
    assert db.get(Candidate, c.id) is not None            # the candidate stays
    assert db.query(Extraction).count() == 0
    assert {x.id for x in db.query(retention.Document)} == {keep_d.id, recent.id}


def test_expire_decision_records_takes_assessments_and_their_reviews(db, req, make_user,
                                                                    make_rubric, make_candidate):
    reviewer = make_user("rev@interfile.co.za", "recruiter")
    rubric = make_rubric(req.id)

    rej = make_candidate(req.id, "Rejected", outcome="not_hired")
    a = Assessment(requisition_id=req.id, candidate_id=rej.id, stage="sift", rubric_id=rubric.id,
                   mandatory_checks=[], criterion_scores=[], band="do_not_advance",
                   weighted_score=Decimal("2.0"), model_id="m", prompt_version="sift.v1")
    db.add(a)
    db.flush()
    db.add(HumanReview(assessment_id=a.id, reviewer_id=reviewer.id, action="accept", reason="ok"))
    db.commit()
    _age(db, a)

    kept = make_candidate(req.id, "Still Here", outcome="in_pipeline")
    b = Assessment(requisition_id=req.id, candidate_id=kept.id, stage="sift", rubric_id=rubric.id,
                   mandatory_checks=[], criterion_scores=[], band="advance",
                   weighted_score=Decimal("4.0"), model_id="m", prompt_version="sift.v1")
    db.add(b)
    db.commit()
    _age(db, b)   # old, but the candidate is not rejected

    n = retention._expire_decision_records(db, _DEC_RULE, _CUTOFF, dry_run=False)
    assert n == 1
    assert db.query(HumanReview).count() == 0
    assert {x.id for x in db.query(Assessment)} == {b.id}


def test_expire_audit_events(db, req):
    old = AuditEvent(action="x", actor_type="system")
    new = AuditEvent(action="y", actor_type="system")
    db.add_all([old, new])
    db.commit()
    _age(db, old)

    assert retention._expire_audit_events(db, _AUDIT_RULE, _CUTOFF, dry_run=True) == 1
    assert db.query(AuditEvent).count() == 2

    assert retention._expire_audit_events(db, _AUDIT_RULE, _CUTOFF, dry_run=False) == 1
    assert [e.action for e in db.query(AuditEvent)] == ["y"]


def test_expire_ee_records_nulls_the_candidate_link_first(db, req, make_candidate, make_ee_record):
    rec = make_ee_record(req.reference, "African")
    _age(db, rec)
    c = make_candidate(req.id, "Linked", ee_record_id=rec.id)

    n = retention._expire_ee_records(db, _EE_RULE, _CUTOFF, dry_run=False)
    assert n == 1
    db.expire_all()
    assert db.get(Candidate, c.id).ee_record_id is None
    from sqlalchemy import text
    assert db.execute(text("SELECT count(*) FROM ee.ee_records")).scalar_one() == 0
