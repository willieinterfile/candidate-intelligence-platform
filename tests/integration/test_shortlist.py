from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("CIP_TEST_DATABASE_URL"),
                                reason="set CIP_TEST_DATABASE_URL to run")

from app.assessments import Assessment
from app.rbac import ASSESSMENT_READ


_T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
_seq = iter(range(1, 10_000))


def _assess(db, req, rubric, cand, *, band, score, stage="sift"):
    a = Assessment(
        requisition_id=req.id, candidate_id=cand.id, stage=stage, rubric_id=rubric.id,
        mandatory_checks=[], band=band,
        weighted_score=Decimal(str(score)) if score is not None else None,
        criterion_scores=[{"criterion": "depth", "score": 4, "confidence": "high",
                           "reasoning": "…", "evidence_refs": [
                               {"document_id": "d1", "page": 1, "quote": "ran the POS rollout"}]}],
        summary=f"band {band}", model_id="claude-sonnet-5", prompt_version="sift.v1",
        created_at=_T0 + timedelta(seconds=next(_seq)),   # deterministic ordering
    )
    db.add(a)
    db.commit()
    return a


@pytest.fixture
def graph(db, as_user, make_user, make_requisition, make_rubric, make_candidate):
    hm = make_user("hm@interfile.co.za", "hiring_manager")
    req = make_requisition(hm.id, status="scoring")
    rubric = make_rubric(req.id)
    as_user(ASSESSMENT_READ, user_id=hm.id)
    return req, rubric, hm


def test_shortlist_is_ranked_best_band_then_score(db, client, graph, make_candidate):
    req, rubric, _ = graph
    low = make_candidate(req.id, "Zoe Low")
    mid = make_candidate(req.id, "Amy Mid")
    top = make_candidate(req.id, "Bea Top")
    _assess(db, req, rubric, low, band="do_not_advance", score=2.1)
    _assess(db, req, rubric, mid, band="borderline", score=3.0)
    _assess(db, req, rubric, top, band="advance", score=4.2)

    r = client.get(f"/requisitions/{req.id}/shortlist")
    assert r.status_code == 200, r.text
    rows = r.json()
    assert [row["display_name"] for row in rows] == ["Bea Top", "Amy Mid", "Zoe Low"]
    assert rows[0]["criterion_scores"][0]["evidence_refs"][0]["quote"] == "ran the POS rollout"


def test_advance_band_ties_break_on_weighted_score(db, client, graph, make_candidate):
    req, rubric, _ = graph
    a = make_candidate(req.id, "Aaron")
    b = make_candidate(req.id, "Beth")
    _assess(db, req, rubric, a, band="advance", score=3.6)
    _assess(db, req, rubric, b, band="advance", score=4.9)
    rows = client.get(f"/requisitions/{req.id}/shortlist").json()
    assert [row["display_name"] for row in rows] == ["Beth", "Aaron"]


def test_only_the_latest_assessment_per_candidate_counts(db, client, graph, make_candidate):
    req, rubric, _ = graph
    c = make_candidate(req.id, "Reassessed")
    old = _assess(db, req, rubric, c, band="do_not_advance", score=2.0)
    new = _assess(db, req, rubric, c, band="advance", score=4.0)
    new.supersedes_id = old.id
    db.commit()

    rows = client.get(f"/requisitions/{req.id}/shortlist").json()
    assert len(rows) == 1
    assert rows[0]["band"] == "advance"
    assert rows[0]["assessment_id"] == str(new.id)


def test_unscored_resolved_candidate_sorts_last_and_status_stays(db, client, graph, make_candidate):
    req, rubric, _ = graph
    scored = make_candidate(req.id, "Scored")
    make_candidate(req.id, "Not Yet")
    _assess(db, req, rubric, scored, band="advance", score=4.0)

    rows = client.get(f"/requisitions/{req.id}/shortlist").json()
    assert [row["display_name"] for row in rows] == ["Scored", "Not Yet"]
    assert rows[1]["band"] is None and rows[1]["assessment_id"] is None

    db.refresh(req)
    assert req.status == "scoring"   # not everyone scored yet


def test_status_advances_to_shortlist_review_once_all_scored(db, client, graph, make_candidate):
    req, rubric, _ = graph
    for i, name in enumerate(("A", "B")):
        c = make_candidate(req.id, name)
        _assess(db, req, rubric, c, band="borderline", score=3.0 + i * 0.1)
    # a rejected candidate must not block the transition
    dropped = make_candidate(req.id, "Dropped", outcome="not_hired")
    _ = dropped

    client.get(f"/requisitions/{req.id}/shortlist")
    db.refresh(req)
    assert req.status == "shortlist_review"


def test_duplicate_and_rejected_candidates_are_excluded(db, client, graph, make_candidate):
    req, rubric, _ = graph
    keep = make_candidate(req.id, "Keeper")
    make_candidate(req.id, "Dupe", identity_status="duplicate", outcome="not_hired")
    _assess(db, req, rubric, keep, band="advance", score=4.0)
    rows = client.get(f"/requisitions/{req.id}/shortlist").json()
    assert [row["display_name"] for row in rows] == ["Keeper"]
