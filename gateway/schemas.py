"""Pydantic models the model's responses MUST validate against. A response that
doesn't parse is an error to retry / flag, never something to store.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator


class EvidenceRef(BaseModel):
    document_id: str
    page: int | None = None
    quote: str = Field(..., description="the exact span the point rests on")


class MandatoryCheck(BaseModel):
    requirement: str                       # rubric mandatory key
    verdict: Literal["pass", "fail", "uncertain"]
    reasoning: str
    evidence_refs: list[EvidenceRef] = []


class CriterionScore(BaseModel):
    criterion: str                         # rubric criterion key
    score: int = Field(ge=1, le=5)
    confidence: Literal["high", "medium", "low"]
    reasoning: str
    evidence_refs: list[EvidenceRef] = []


class SiftAssessment(BaseModel):
    mandatory_checks: list[MandatoryCheck]
    criterion_scores: list[CriterionScore]
    summary: str = Field(..., description="2-3 sentences, plain, no invented facts")

    def has_citations(self) -> bool:
        return all(
            c.evidence_refs or c.confidence == "low"
            for c in self.criterion_scores
        )


class HolisticAssessment(SiftAssessment):
    changed_since_sift: str
    open_questions: list[str] = []
    source_conflicts: list[str] = []


# --- CV profile extraction (ingest) -------------------------------------

class ProvenanceEntry(BaseModel):
    field: str = Field(..., description="dotted path into data, e.g. 'work_history[0].employer'")
    page: int | None = None
    quote: str = Field(..., description="verbatim span the value was taken from")


class WorkEntry(BaseModel):
    employer: str | None = None
    title: str | None = None
    start: str | None = Field(None, description="as written, e.g. 'March 2024' or '2019'")
    end: str | None = Field(None, description="as written, or 'present'")
    is_current: bool = False
    summary: str = Field("", description="what they did, in their own words, condensed — no invention")


class EducationEntry(BaseModel):
    institution: str | None = None
    qualification: str | None = None
    completed: str | None = Field(None, description="year as written, or 'in progress'")


class CvProfile(BaseModel):
    """Structured CV content. Names / contact details are already tokenised by
    redaction before the model sees the text, so this never carries raw PII.
    """
    stated_name_token: str = Field("", description="the name token as it appears in the CV body, e.g. 'Candidate A' — or a real name only if redaction missed it (flag that)")
    location: str | None = Field(None, description="town / province if stated")
    matric: bool | None = Field(None, description="true if a Grade 12 / NSC is evidenced")
    education: list[EducationEntry] = []
    work_history: list[WorkEntry] = []
    skills: list[str] = []
    certifications: list[str] = []
    languages: list[str] = []
    sql_evidence: Literal["explicit", "familiar", "none"] = Field(
        "none", description="'explicit' = a role or qualification shows hands-on SQL/DB query work; "
                            "'familiar' = 'exposure to' / 'learning' / certificate only; 'none' = not mentioned"
    )
    total_years_experience: float | None = Field(
        None, description="rough sum of professional work history in years; null if it cannot be estimated"
    )
    notes: str = Field("", description="anything a screener should know: garbled source, gaps, obvious inflation to probe — do not lower any judgement here, just flag")
    provenance: list[ProvenanceEntry] = []

    def is_thin(self) -> bool:
        """Not enough was extracted to screen on — route to manual review."""
        return not self.work_history and not self.education


# --- rubric draft (job spec -> draft screening rubric) -----------------

_EVIDENCE_SOURCES = ("cv", "transcript_r1", "transcript_r2", "oad", "sql_test")


class RubricMandatory(BaseModel):
    key: str = Field(..., description="stable snake_case identifier — every candidate is scored against it")
    text: str
    fail_if: str | None = Field(
        None, description="the disqualifying case in plain terms; null routes an unclear candidate to a person"
    )
    verdict_guidance: str | None = None
    note: str | None = None


class RubricCriterion(BaseModel):
    key: str = Field(..., description="stable snake_case identifier")
    weight: int = Field(..., ge=1, description="relative integer, not a percentage")
    text: str = Field(..., description="what strong evidence looks like")
    evidence: list[str] = []
    note: str | None = None

    @model_validator(mode="after")
    def _known_evidence_sources(self) -> "RubricCriterion":
        bad = [e for e in self.evidence if e not in _EVIDENCE_SOURCES]
        if bad:
            raise ValueError(f"unknown evidence source(s) {bad}; allowed: {list(_EVIDENCE_SOURCES)}")
        return self


class RubricDraft(BaseModel):
    """The 'job description -> draft rubric' shape. A hiring manager then edits
    and approves it (rubrics.approve) — this is a starting point, not the
    instrument. Stored as ``Rubric.content``; see config/rubric.dha-consultant.yml
    for the hand-authored pilot equivalent.
    """
    mandatory: list[RubricMandatory]
    criteria: list[RubricCriterion]
    oad_mapping: dict = {}
    bands: dict[str, str] = {}

    @model_validator(mode="after")
    def _keys_are_unique(self) -> "RubricDraft":
        for label, items in (("mandatory", self.mandatory), ("criteria", self.criteria)):
            keys = [i.key for i in items]
            dupes = sorted({k for k in keys if keys.count(k) > 1})
            if dupes:
                raise ValueError(f"duplicate {label} key(s): {dupes}")
        if not self.criteria:
            raise ValueError("a rubric needs at least one weighted criterion")
        return self
