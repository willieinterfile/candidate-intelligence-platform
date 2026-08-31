"""workers.evaluate._score_and_band — the weighted roll-up and band decision.

Pure function over a parsed SiftAssessment + rubric content. Importing
workers.evaluate pulls the app models (SQLAlchemy) and the gateway (pydantic),
so this is gated on those being installed.
"""
from __future__ import annotations

import pytest

pytest.importorskip("pydantic")
pytest.importorskip("sqlalchemy")

from gateway.schemas import SiftAssessment
from workers.evaluate import _score_and_band

RUBRIC = {
    "criteria": [
        {"key": "depth", "weight": 20},
        {"key": "itsm", "weight": 10},
        {"key": "comms", "weight": 5},
    ]
}


def _mk(mandatory: list[tuple[str, str]], scores: list[tuple[str, int]]) -> SiftAssessment:
    return SiftAssessment.model_validate({
        "mandatory_checks": [
            {"requirement": k, "verdict": v, "reasoning": "..."} for k, v in mandatory
        ],
        "criterion_scores": [
            {"criterion": k, "score": s, "confidence": "high", "reasoning": "...",
             "evidence_refs": [{"document_id": "d", "quote": "q"}]}
            for k, s in scores
        ],
        "summary": "s",
    })


def test_mandatory_fail_forces_do_not_advance_and_no_score():
    parsed = _mk([("matric", "fail")], [("depth", 5), ("itsm", 5), ("comms", 5)])
    weighted, band = _score_and_band(parsed, RUBRIC)
    assert weighted is None
    assert band == "do_not_advance"


def test_weighted_average_uses_rubric_weights():
    # depth=4 (w20), itsm=2 (w10), comms=5 (w5)  -> (80+20+25)/35 = 3.57 -> 3.57 rounds to 3.57
    parsed = _mk([("matric", "pass")], [("depth", 4), ("itsm", 2), ("comms", 5)])
    weighted, band = _score_and_band(parsed, RUBRIC)
    assert weighted == pytest.approx(3.57, abs=0.01)
    assert band == "advance"  # >= 3.5


def test_uncertain_mandatory_caps_at_borderline_even_with_a_high_score():
    parsed = _mk([("oracle_sql", "uncertain")], [("depth", 5), ("itsm", 5), ("comms", 5)])
    weighted, band = _score_and_band(parsed, RUBRIC)
    assert weighted == pytest.approx(5.0)
    assert band == "borderline"


def test_low_weighted_score_is_do_not_advance():
    parsed = _mk([("matric", "pass")], [("depth", 2), ("itsm", 2), ("comms", 2)])
    weighted, band = _score_and_band(parsed, RUBRIC)
    assert weighted == pytest.approx(2.0)
    assert band == "do_not_advance"


def test_mid_score_is_borderline():
    parsed = _mk([("matric", "pass")], [("depth", 3), ("itsm", 3), ("comms", 3)])
    weighted, band = _score_and_band(parsed, RUBRIC)
    assert weighted == pytest.approx(3.0)
    assert band == "borderline"


def test_unknown_criterion_defaults_to_weight_1():
    parsed = _mk([("matric", "pass")], [("mystery", 4)])
    weighted, band = _score_and_band(parsed, RUBRIC)
    assert weighted == pytest.approx(4.0)
