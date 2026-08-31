from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("CIP_TEST_DATABASE_URL"),
                                reason="set CIP_TEST_DATABASE_URL to run")

from app.assessments import Assessment
from app.rbac import ADVERSE_IMPACT_RUN, EE_READ

_T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
_seq = iter(range(1, 10_000))


def _score(db, req, rubric, cand, band):
    db.add(Assessment(requisition_id=req.id, candidate_id=cand.id, stage="sift",
                      rubric_id=rubric.id, mandatory_checks=[], criterion_scores=[],
                      band=band, weighted_score=Decimal("3.0"),
                      model_id="m", prompt_version="sift.v1",
                      created_at=_T0 + timedelta(seconds=next(_seq))))
    db.commit()


@pytest.fixture
def graph(db, as_user, make_user, make_requisition, make_rubric):
    admin = make_user("admin@interfile.co.za", "hr_admin")
    req = make_requisition(admin.id, status="scoring", reference="R7")
    rubric = make_rubric(req.id)
    as_user(ADVERSE_IMPACT_RUN, "requisition.read", user_id=admin.id)
    return req, rubric, admin


def test_four_fifths_flag_trips_on_a_disparity(db, client, graph, make_candidate, make_ee_record):
    req, rubric, _ = graph
    # group A: 6 scored, 5 advanced -> 0.833 ; group B: 6 scored, 2 advanced -> 0.333
    for grp, advanced_n in (("African", 5), ("White", 2)):
        for i in range(6):
            rec = make_ee_record("R7", grp)
            c = make_candidate(req.id, f"{grp}{i}", ee_record_id=rec.id)
            _score(db, req, rubric, c, "advance" if i < advanced_n else "do_not_advance")

    r = client.get(f"/requisitions/{req.id}/adverse-impact")
    assert r.status_code == 200, r.text
    body = r.json()
    rates = {g["group"]: g for g in body["groups"]}
    assert rates["African"]["selection_rate"] == pytest.approx(0.833, abs=0.001)
    assert rates["White"]["selection_rate"] == pytest.approx(0.333, abs=0.001)
    assert body["impact_ratio"] == pytest.approx(0.4, abs=0.01)
    assert body["four_fifths_flag"] is True


def test_small_and_undeclared_groups_are_shown_but_not_counted(db, client, graph,
                                                               make_candidate, make_ee_record):
    req, rubric, _ = graph
    for i in range(6):                       # counted
        rec = make_ee_record("R7", "African")
        c = make_candidate(req.id, f"a{i}", ee_record_id=rec.id)
        _score(db, req, rubric, c, "advance")
    for i in range(2):                       # too small
        rec = make_ee_record("R7", "Indian")
        c = make_candidate(req.id, f"i{i}", ee_record_id=rec.id)
        _score(db, req, rubric, c, "do_not_advance")
    for i in range(4):                       # no ee link -> not_declared
        c = make_candidate(req.id, f"n{i}")
        _score(db, req, rubric, c, "do_not_advance")

    body = client.get(f"/requisitions/{req.id}/adverse-impact").json()
    counted = {g["group"]: g["counted_in_ratio"] for g in body["groups"]}
    assert counted == {"African": True, "Indian": False, "not_declared": False}
    assert body["impact_ratio"] is None      # only one counted group
    assert body["four_fifths_flag"] is False


def test_unscored_candidates_are_outside_the_rate(db, client, graph, make_candidate, make_ee_record):
    req, rubric, _ = graph
    rec = make_ee_record("R7", "African")
    scored = make_candidate(req.id, "scored", ee_record_id=rec.id)
    _score(db, req, rubric, scored, "advance")
    rec2 = make_ee_record("R7", "African")
    make_candidate(req.id, "pending", ee_record_id=rec2.id)   # no assessment

    body = client.get(f"/requisitions/{req.id}/adverse-impact").json()
    african = next(g for g in body["groups"] if g["group"] == "African")
    assert african["scored"] == 1


def test_ee_records_endpoint_filters_by_ref_and_needs_ee_read(db, client, as_user, make_ee_record):
    make_ee_record("R7", "African", gender="F", disability=False)
    make_ee_record("R9", "White")

    as_user("something.else")
    assert client.get("/ee/records").status_code == 403

    as_user(EE_READ)
    rows = client.get("/ee/records", params={"requisition_ref": "R7"}).json()
    assert len(rows) == 1
    assert rows[0]["designated_group"] == "African"
    assert rows[0]["gender"] == "F"
