"""gateway.schemas — the shapes a model response MUST validate against
(invariant 5: every score carries evidence, or it is explicitly low-confidence).
"""
from __future__ import annotations

import pathlib

import pytest

pytest.importorskip("pydantic")

from pydantic import ValidationError

from gateway.schemas import CriterionScore, RubricDraft, SiftAssessment


def _crit(key: str, score: int, confidence: str, cited: bool) -> dict:
    d = {"criterion": key, "score": score, "confidence": confidence, "reasoning": "..."}
    if cited:
        d["evidence_refs"] = [{"document_id": "doc-1", "page": 1, "quote": "ran the POS rollout"}]
    return d


def test_valid_sift_assessment_parses():
    a = SiftAssessment.model_validate({
        "mandatory_checks": [
            {"requirement": "matric", "verdict": "pass", "reasoning": "NSC listed",
             "evidence_refs": [{"document_id": "doc-1", "quote": "National Senior Certificate"}]}
        ],
        "criterion_scores": [_crit("technical_support_depth", 4, "high", cited=True)],
        "summary": "Solid second-line support history; SQL depth unproven.",
    })
    assert a.criterion_scores[0].score == 4


@pytest.mark.parametrize("bad_score", [0, 6, -1])
def test_score_must_be_1_to_5(bad_score):
    with pytest.raises(ValidationError):
        CriterionScore.model_validate(_crit("x", bad_score, "high", cited=True))


def test_bad_verdict_rejected():
    with pytest.raises(ValidationError):
        SiftAssessment.model_validate({
            "mandatory_checks": [{"requirement": "matric", "verdict": "maybe", "reasoning": "?"}],
            "criterion_scores": [],
            "summary": "s",
        })


def test_has_citations_true_when_every_score_is_cited_or_low_confidence():
    a = SiftAssessment.model_validate({
        "mandatory_checks": [],
        "criterion_scores": [
            _crit("a", 4, "high", cited=True),
            _crit("b", 2, "low", cited=False),   # low confidence is allowed to be uncited
        ],
        "summary": "s",
    })
    assert a.has_citations() is True


def test_has_citations_false_when_a_confident_score_is_uncited():
    a = SiftAssessment.model_validate({
        "mandatory_checks": [],
        "criterion_scores": [_crit("a", 5, "high", cited=False)],
        "summary": "s",
    })
    assert a.has_citations() is False


# --- RubricDraft (job spec -> draft rubric) ---------------------------------

_MIN_DRAFT = {
    "mandatory": [
        {"key": "matric", "text": "Grade 12 / NSC", "fail_if": "No matric and no equivalent"},
        {"key": "oracle_sql", "text": "SQL capability", "fail_if": None,
         "verdict_guidance": "uncertain if 'exposure to' only"},
    ],
    "criteria": [
        {"key": "support_depth", "weight": 20, "text": "Depth of hands-on support",
         "evidence": ["cv", "transcript_r1"]},
        {"key": "sql_depth", "weight": 12, "text": "Practical SQL", "evidence": ["cv", "sql_test"]},
    ],
    "oad_mapping": {},
    "bands": {"advance": ">= 3.5", "borderline": "2.8 - 3.5", "do_not_advance": "< 2.8"},
}


def test_valid_rubric_draft_parses():
    d = RubricDraft.model_validate(_MIN_DRAFT)
    assert [c.key for c in d.criteria] == ["support_depth", "sql_depth"]
    assert d.mandatory[1].fail_if is None


def test_criterion_weight_must_be_at_least_one():
    bad = {**_MIN_DRAFT, "criteria": [{"key": "x", "weight": 0, "text": "t"}]}
    with pytest.raises(ValidationError):
        RubricDraft.model_validate(bad)


def test_duplicate_criterion_keys_rejected():
    bad = {**_MIN_DRAFT, "criteria": [
        {"key": "dup", "weight": 5, "text": "a"},
        {"key": "dup", "weight": 5, "text": "b"},
    ]}
    with pytest.raises(ValidationError, match="duplicate criteria key"):
        RubricDraft.model_validate(bad)


def test_unknown_evidence_source_rejected():
    bad = {**_MIN_DRAFT, "criteria": [
        {"key": "x", "weight": 5, "text": "t", "evidence": ["cv", "linkedin"]},
    ]}
    with pytest.raises(ValidationError, match="unknown evidence source"):
        RubricDraft.model_validate(bad)


def test_rubric_draft_needs_at_least_one_criterion():
    with pytest.raises(ValidationError, match="at least one weighted criterion"):
        RubricDraft.model_validate({**_MIN_DRAFT, "criteria": []})


def test_dry_run_stub_is_a_valid_rubric_draft():
    """GATEWAY_DRY_RUN must return something RubricDraft accepts, or parse_job_spec
    can't be wired end to end without spend."""
    pytest.importorskip("sqlalchemy")  # gateway.client imports app.config
    from gateway.client import _dry_run_stub
    RubricDraft.model_validate(_dry_run_stub(RubricDraft))


def test_hand_authored_pilot_rubric_matches_the_draft_shape():
    """config/rubric.dha-consultant.yml is the human equivalent of a parsed
    draft — it must satisfy the same schema."""
    yaml = pytest.importorskip("yaml")
    path = pathlib.Path(__file__).resolve().parents[1] / "config" / "rubric.dha-consultant.yml"
    content = yaml.safe_load(path.read_text(encoding="utf-8"))
    d = RubricDraft.model_validate(content)
    assert len(d.criteria) >= 3
    assert any(m.fail_if is None for m in d.mandatory)  # oracle_sql never auto-fails
