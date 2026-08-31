"""Integration coverage for the admin / dashboard endpoints:
user management, document download, decision status transitions, requisition summary.
"""
from __future__ import annotations

import os
from decimal import Decimal

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("CIP_TEST_DATABASE_URL"),
                                reason="set CIP_TEST_DATABASE_URL to run")

from app import documents as documents_mod
from app.assessments import Assessment
from app.auth import User
from app.candidates import Candidate
from app.rbac import (ASSESSMENT_READ, DECISION_RECORD, REQUISITION_READ, USER_MANAGE)


# --- user management -----------------------------------------------------

@pytest.fixture
def admin(as_user, make_user):
    u = make_user("admin@interfile.co.za", "hr_admin")
    as_user(USER_MANAGE, user_id=u.id)
    return u


def test_create_list_and_patch_user(db, client, admin):
    r = client.post("/users", json={"email": "new@interfile.co.za", "display_name": "New Person",
                                    "password": "longenough1", "roles": ["recruiter"]})
    assert r.status_code == 201, r.text
    uid = r.json()["id"]
    assert r.json()["roles"] == ["recruiter"]

    listing = client.get("/users").json()
    assert {u["email"] for u in listing} >= {"admin@interfile.co.za", "new@interfile.co.za"}

    r = client.patch(f"/users/{uid}", json={"roles": ["recruiter", "auditor"], "status": "disabled"})
    assert r.status_code == 200
    assert sorted(r.json()["roles"]) == ["auditor", "recruiter"]
    assert r.json()["status"] == "disabled"


def test_create_user_rejects_duplicates_short_passwords_and_bad_roles(db, client, admin):
    assert client.post("/users", json={"email": "a@b.co", "display_name": "x",
                                       "password": "short"}).status_code == 400
    assert client.post("/users", json={"email": "a@b.co", "display_name": "x", "password": "longenough1",
                                       "roles": ["wizard"]}).status_code == 400
    client.post("/users", json={"email": "dup@b.co", "display_name": "x", "password": "longenough1"})
    assert client.post("/users", json={"email": "dup@b.co", "display_name": "y",
                                       "password": "longenough1"}).status_code == 409


def test_admin_cannot_disable_their_own_account(db, client, admin):
    r = client.patch(f"/users/{admin.id}", json={"status": "disabled"})
    assert r.status_code == 400
    assert db.get(User, admin.id).status == "active"


def test_password_reset(db, client, admin, make_user):
    target = make_user("victim@interfile.co.za", "auditor")
    before = db.get(User, target.id).password_hash
    r = client.post(f"/users/{target.id}/password", json={"password": "brandnewpass9"})
    assert r.status_code == 204
    db.expire_all()
    assert db.get(User, target.id).password_hash != before


# --- document download -------------------------------------------------

def test_download_document_streams_bytes(db, client, as_user, make_user, make_requisition,
                                         make_candidate, make_document, monkeypatch):
    monkeypatch.setattr(documents_mod, "get_object", lambda key: b"%PDF-1.4 fake cv bytes")
    hm = make_user("hm@interfile.co.za", "hiring_manager")
    req = make_requisition(hm.id, status="scoring")
    cand = make_candidate(req.id, "Jane")
    doc = make_document(req.id, cand.id, doc_type="cv")
    as_user(REQUISITION_READ, user_id=hm.id)

    r = client.get(f"/requisitions/{req.id}/documents/{doc.id}/content")
    assert r.status_code == 200
    assert r.content == b"%PDF-1.4 fake cv bytes"
    assert r.headers["content-type"] == "application/pdf"
    assert doc.filename in r.headers["content-disposition"]

    assert client.get(f"/requisitions/{req.id}/documents/{cand.id}/content").status_code == 404


# --- decision status transitions -------------------------------------

@pytest.fixture
def decision_graph(db, as_user, make_user, make_requisition, make_candidate):
    hm = make_user("hm@interfile.co.za", "hiring_manager")
    req = make_requisition(hm.id, status="shortlist_review")
    a = make_candidate(req.id, "Advance Me")
    b = make_candidate(req.id, "Reject Me")
    as_user(DECISION_RECORD, REQUISITION_READ, user_id=hm.id)
    return req, a, b


def test_sift_decision_moves_requisition_into_interviews(db, client, decision_graph):
    req, a, b = decision_graph
    r = client.post(f"/requisitions/{req.id}/decisions", json={
        "stage": "sift", "advanced": [str(a.id)], "rejected": [str(b.id)],
        "rationale": "a is a clear advance; b fails the mandatory SQL gate"})
    assert r.status_code == 201, r.text
    db.refresh(req)
    assert req.status == "in_interviews"
    assert db.get(Candidate, a.id).outcome == "in_pipeline"
    assert db.get(Candidate, b.id).outcome == "not_hired"


def test_final_stage_decision_closes_and_hires(db, client, decision_graph):
    req, a, b = decision_graph
    client.post(f"/requisitions/{req.id}/decisions", json={
        "stage": "hire", "advanced": [str(a.id)], "rejected": [str(b.id)],
        "rationale": "offer to a"})
    db.refresh(req)
    assert req.status == "closed"
    assert db.get(Candidate, a.id).outcome == "hired"


def test_advancing_nobody_closes_the_requisition(db, client, decision_graph):
    req, a, b = decision_graph
    client.post(f"/requisitions/{req.id}/decisions", json={
        "stage": "sift", "advanced": [], "rejected": [str(a.id), str(b.id)],
        "rationale": "no one meets the bar"})
    db.refresh(req)
    assert req.status == "closed"


# --- requisition summary --------------------------------------------

def test_summary_counts_candidates_bands_and_documents(db, client, as_user, make_user,
                                                       make_requisition, make_rubric,
                                                       make_candidate, make_document):
    hm = make_user("hm@interfile.co.za", "hiring_manager")
    req = make_requisition(hm.id, status="scoring")
    rubric = make_rubric(req.id)
    as_user(ASSESSMENT_READ, user_id=hm.id)

    adv = make_candidate(req.id, "Advance")
    bor = make_candidate(req.id, "Borderline")
    make_candidate(req.id, "Unscored")
    make_candidate(req.id, "In Queue", identity_status="needs_confirmation")
    make_candidate(req.id, "Rejected", outcome="not_hired")
    for c, band, score in ((adv, "advance", "4.1"), (bor, "borderline", "3.0")):
        db.add(Assessment(requisition_id=req.id, candidate_id=c.id, stage="sift",
                          rubric_id=rubric.id, mandatory_checks=[], criterion_scores=[],
                          band=band, weighted_score=Decimal(score), model_id="m",
                          prompt_version="sift.v1"))
    make_document(req.id, doc_type="cv_bundle")
    make_document(req.id, adv.id, doc_type="cv")
    db.commit()

    s = client.get(f"/requisitions/{req.id}/summary").json()
    assert s["candidates_total"] == 5
    assert s["resolved"] == 3          # adv, bor, unscored (queue + rejected excluded)
    assert s["in_manual_queue"] == 1
    assert s["scored"] == 2
    assert s["band_breakdown"] == {"advance": 1, "borderline": 1, "unscored": 1}
    assert s["documents"] == {"cv_bundle": 1, "cv": 1}
