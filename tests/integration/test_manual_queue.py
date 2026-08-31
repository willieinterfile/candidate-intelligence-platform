from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("CIP_TEST_DATABASE_URL"),
                                reason="set CIP_TEST_DATABASE_URL to run")

from app.audit import AuditEvent
from app.candidates import Candidate
from app.extractions import Extraction
from app.rbac import MANUAL_QUEUE_RESOLVE, REQUISITION_READ


@pytest.fixture
def setup(db, as_user, make_user, make_requisition, make_candidate):
    hm = make_user("hm@interfile.co.za", "hiring_manager")
    req = make_requisition(hm.id, status="ingesting")
    as_user(MANUAL_QUEUE_RESOLVE, REQUISITION_READ, user_id=hm.id)
    return req, hm


def test_confirm_resolves_and_corrects_the_name(db, client, setup, make_candidate):
    req, _ = setup
    c = make_candidate(req.id, "Jane Doe", identity_status="needs_confirmation")

    r = client.post(f"/requisitions/{req.id}/candidates/{c.id}/resolve",
                    json={"action": "confirm", "display_name": "Jane A. Doe",
                          "reason": "matched the CV header"})
    assert r.status_code == 200, r.text
    assert r.json()["identity_status"] == "resolved"
    assert r.json()["display_name"] == "Jane A. Doe"

    ev = db.query(AuditEvent).filter(AuditEvent.action == "manual_queue.confirm").one()
    assert ev.entity_id == str(c.id)


def test_duplicate_folds_into_the_target_and_leaves_scoring(db, client, setup, make_candidate):
    req, _ = setup
    keep = make_candidate(req.id, "John Smith")
    dupe = make_candidate(req.id, "J. Smith", identity_status="needs_confirmation")

    r = client.post(f"/requisitions/{req.id}/candidates/{dupe.id}/resolve",
                    json={"action": "duplicate", "merged_into_id": str(keep.id),
                          "reason": "same CV content as John Smith"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["identity_status"] == "duplicate"
    assert body["merged_into_id"] == str(keep.id)
    assert body["outcome"] == "not_hired"


def test_duplicate_requires_a_valid_target(db, client, setup, make_candidate, make_requisition, make_user):
    req, _ = setup
    dupe = make_candidate(req.id, "Ann", identity_status="needs_confirmation")

    base = f"/requisitions/{req.id}/candidates/{dupe.id}/resolve"
    assert client.post(base, json={"action": "duplicate", "reason": "x"}).status_code == 400
    assert client.post(base, json={"action": "duplicate", "merged_into_id": str(dupe.id),
                                   "reason": "x"}).status_code == 400
    other_hm = make_user("hm2@interfile.co.za", "hiring_manager")
    other_req = make_requisition(other_hm.id, reference="R0002")
    stranger = make_candidate(other_req.id, "Outsider")
    assert client.post(base, json={"action": "duplicate", "merged_into_id": str(stranger.id),
                                   "reason": "x"}).status_code == 400


def test_reject_marks_not_hired(db, client, setup, make_candidate):
    req, _ = setup
    c = make_candidate(req.id, "Bob", identity_status="unreadable")
    r = client.post(f"/requisitions/{req.id}/candidates/{c.id}/resolve",
                    json={"action": "reject", "reason": "illegible scan, no usable data"})
    assert r.status_code == 200
    assert r.json()["outcome"] == "not_hired"


def test_resolve_on_a_settled_candidate_is_409(db, client, setup, make_candidate):
    req, _ = setup
    c = make_candidate(req.id, "Done", identity_status="resolved")
    r = client.post(f"/requisitions/{req.id}/candidates/{c.id}/resolve",
                    json={"action": "confirm", "reason": "x"})
    assert r.status_code == 409


def test_queue_shows_only_open_items_with_their_reason(db, client, setup, make_candidate, make_document):
    req, _ = setup
    c1 = make_candidate(req.id, "Needs Check", identity_status="needs_confirmation")
    make_candidate(req.id, "Unreadable One", identity_status="unreadable")
    make_candidate(req.id, "Fine", identity_status="resolved")
    doc = make_document(req.id, c1.id)
    db.add(AuditEvent(action="ingest.manual_review", entity_type="candidate",
                      entity_id=str(c1.id), actor_type="system",
                      detail="CV body name differs from the contents-list name"))
    db.add(Extraction(document_id=doc.id, candidate_id=c1.id, kind="cv_profile",
                      data={}, provenance=[]))
    db.commit()

    r = client.get(f"/requisitions/{req.id}/candidates/queue")
    assert r.status_code == 200
    rows = {row["display_name"]: row for row in r.json()}
    assert set(rows) == {"Needs Check", "Unreadable One"}
    assert rows["Needs Check"]["reason"] == "CV body name differs from the contents-list name"
    assert rows["Needs Check"]["has_extraction"] is True
    assert rows["Unreadable One"]["has_extraction"] is False

    client.post(f"/requisitions/{req.id}/candidates/{c1.id}/resolve",
                json={"action": "confirm", "reason": "ok"})
    after = client.get(f"/requisitions/{req.id}/candidates/queue").json()
    assert [row["display_name"] for row in after] == ["Unreadable One"]
