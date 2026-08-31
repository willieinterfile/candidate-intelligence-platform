"""workers.evaluate.evaluate_candidate end to end (real DB, GATEWAY_DRY_RUN).

No object storage is touched — the worker reads the candidate's Extraction rows,
not the source PDFs.
"""
from __future__ import annotations

import asyncio
import os

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("CIP_TEST_DATABASE_URL"),
                                reason="set CIP_TEST_DATABASE_URL to run")

from app.assessments import Assessment
from app.audit import AuditEvent
from app.extractions import Extraction
from gateway.client import GatewayResult
from gateway.schemas import SiftAssessment
from workers import evaluate
from workers.evaluate import evaluate_candidate

_CV = {
    "location": "Tembisa", "matric": True, "sql_evidence": "familiar",
    "total_years_experience": 3.0,
    "work_history": [{"employer": "Acme", "title": "Support Agent", "start": "2021",
                      "end": "present", "is_current": True, "summary": "POS + desktop support"}],
    "education": [], "skills": ["Windows"], "certifications": [], "languages": ["English"],
}


@pytest.fixture
def scored_candidate(db, make_user, make_requisition, make_rubric, make_candidate, make_document):
    hm = make_user("hm@interfile.co.za", "hiring_manager")
    req = make_requisition(hm.id, status="scoring")
    rubric = make_rubric(req.id, status="approved")
    cand = make_candidate(req.id, "Thandeka Mokoena")
    doc = make_document(req.id, cand.id, doc_type="cv")
    db.add(Extraction(document_id=doc.id, candidate_id=cand.id, kind="cv_profile",
                      data=_CV, provenance=[{"field": "work_history[0].employer",
                                             "page": 1, "quote": "Acme (Pty) Ltd"}]))
    db.commit()
    return req, rubric, cand, doc


def test_dry_run_writes_an_assessment_and_a_gateway_audit_row(db, scored_candidate):
    req, rubric, cand, _ = scored_candidate

    out = asyncio.run(evaluate_candidate({}, str(cand.id), str(rubric.id), "sift"))
    assert out["band"] == "manual_review"   # dry-run stub has no criterion scores

    a = db.query(Assessment).filter(Assessment.candidate_id == cand.id).one()
    assert a.stage == "sift"
    assert a.prompt_version == "sift.v1"
    assert a.rubric_id == rubric.id
    assert a.supersedes_id is None

    ev = db.query(AuditEvent).filter(AuditEvent.action == "gateway.call",
                                     AuditEvent.entity_id == str(a.id)).one()
    assert "manual_review" in (ev.detail or "")


def test_rescoring_supersedes_the_previous_assessment(db, scored_candidate):
    req, rubric, cand, _ = scored_candidate
    asyncio.run(evaluate_candidate({}, str(cand.id), str(rubric.id), "sift"))
    asyncio.run(evaluate_candidate({}, str(cand.id), str(rubric.id), "sift"))

    rows = db.query(Assessment).filter(Assessment.candidate_id == cand.id) \
             .order_by(Assessment.created_at).all()
    assert len(rows) == 2
    assert rows[1].supersedes_id == rows[0].id


def test_refuses_to_score_against_an_unapproved_rubric(db, make_user, make_requisition,
                                                      make_rubric, make_candidate, make_document):
    hm = make_user("hm@interfile.co.za", "hiring_manager")
    req = make_requisition(hm.id, status="scoring")
    rubric = make_rubric(req.id, status="draft")
    cand = make_candidate(req.id, "X")
    doc = make_document(req.id, cand.id)
    db.add(Extraction(document_id=doc.id, candidate_id=cand.id, kind="cv_profile",
                      data=_CV, provenance=[]))
    db.commit()

    with pytest.raises(RuntimeError, match="non-approved rubric"):
        asyncio.run(evaluate_candidate({}, str(cand.id), str(rubric.id), "sift"))
    assert db.query(Assessment).count() == 0


def test_a_citation_to_an_unknown_document_is_flagged(db, scored_candidate, monkeypatch):
    req, rubric, cand, doc = scored_candidate

    fabricated = SiftAssessment(
        mandatory_checks=[],
        criterion_scores=[{"criterion": "depth", "score": 5, "confidence": "high",
                           "reasoning": "…", "evidence_refs": [
                               {"document_id": "ghost-doc", "page": 1, "quote": "invented"}]}],
        summary="cites a document that was never supplied",
    )

    def _fake_complete_json(**kw):
        return GatewayResult(parsed=fabricated, raw_text="{}", prompt_version="sift.v1",
                             model_id="claude-sonnet-5", input_tokens=1, output_tokens=1,
                             cost_usd=0.0, cached=False)

    monkeypatch.setattr(evaluate.gateway, "complete_json", _fake_complete_json)

    asyncio.run(evaluate_candidate({}, str(cand.id), str(rubric.id), "sift"))

    flags = db.query(AuditEvent).filter(AuditEvent.action == "assessment.flag").all()
    assert any("unknown document" in (f.detail or "") for f in flags)
