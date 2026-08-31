"""workers.evaluate._assemble_evidence — structured Extraction(s) -> the citable
text block the sift prompt reads.

Importing workers.evaluate pulls the app models (SQLAlchemy) and the gateway
(pydantic), so this is gated on those being installed.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("pydantic")
pytest.importorskip("sqlalchemy")

from workers.evaluate import _assemble_evidence

DOC_ID = "11111111-1111-1111-1111-111111111111"

PROFILE = {
    "location": "Tembisa, Gauteng",
    "matric": True,
    "total_years_experience": 3.5,
    "sql_evidence": "familiar",
    "education": [
        {"institution": "Tshwane University of Technology",
         "qualification": "National Diploma: Information Technology", "completed": "2019"},
    ],
    "work_history": [
        {"employer": "Acme Retail", "title": "Technical Support Agent",
         "start": "March 2022", "end": "present", "is_current": True,
         "summary": "First- and second-line support for POS terminals and Windows desktops."},
        {"employer": "HelpCo", "title": "Service Desk Intern",
         "start": "2021", "end": "2022", "is_current": False, "summary": ""},
    ],
    "skills": ["Windows 10", "Active Directory", "POS support"],
    "certifications": ["CompTIA A+"],
    "languages": ["English", "isiZulu"],
    "notes": "Dates on the HelpCo role are approximate.",
}

PROVENANCE = [
    {"field": "work_history[0].employer", "page": 1, "quote": "Acme Retail (Pty) Ltd"},
    {"field": "matric", "page": 2, "quote": "National Senior Certificate, 2016"},
]


def _ex(kind="cv_profile", data=None, provenance=None, ocr_used=False, document_id=DOC_ID):
    return SimpleNamespace(kind=kind, document_id=document_id,
                           data=data if data is not None else PROFILE,
                           provenance=provenance if provenance is not None else PROVENANCE,
                           ocr_used=ocr_used)


def test_returns_the_document_id_for_citation():
    text, doc_ids = _assemble_evidence([_ex()])
    assert doc_ids == [DOC_ID]
    assert f"document_id: {DOC_ID}" in text


def test_renders_work_history_education_and_flags_current_role():
    text, _ = _assemble_evidence([_ex()])
    assert "Technical Support Agent, Acme Retail (March 2022 – present) [current]" in text
    assert "National Diploma: Information Technology — Tshwane University of Technology (2019)" in text
    assert "Matric / Grade 12: yes" in text
    assert "SQL / database evidence: familiar" in text


def test_includes_verbatim_provenance_spans():
    text, _ = _assemble_evidence([_ex()])
    assert '"Acme Retail (Pty) Ltd"' in text
    assert "work_history[0].employer — p1 —" in text


def test_ocr_recovered_text_is_marked():
    text, _ = _assemble_evidence([_ex(ocr_used=True)])
    assert "OCR" in text


def test_missing_fields_degrade_gracefully():
    text, doc_ids = _assemble_evidence([_ex(data={"sql_evidence": "none"}, provenance=[])])
    assert doc_ids == [DOC_ID]
    assert "Matric / Grade 12: not stated" in text
    assert "Approx. total professional experience: not estimated" in text
    assert "Work history (as listed on the CV):\n  - none recorded" in text
    assert "Education:\n  - none recorded" in text


def test_non_cv_profile_extractions_are_skipped():
    with pytest.raises(ValueError):
        _assemble_evidence([_ex(kind="oad_report")])


def test_no_extractions_raises_for_manual_review():
    with pytest.raises(ValueError):
        _assemble_evidence([])
