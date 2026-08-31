"""workers.ingest helpers — bundle splitting, text-quality scoring, ToC/CV name
divergence. The OCR path (`_text_or_ocr` calling `ocrmypdf`) is exercised in the
container, not here.
"""
from __future__ import annotations

import pytest

pytest.importorskip("pydantic")
pytest.importorskip("sqlalchemy")
fitz = pytest.importorskip("fitz")

from workers.ingest import (
    _body_name_matches,
    _parse_text_toc,
    _split_by_contents,
    _text_quality_score,
)


def _make_bundle() -> "fitz.Document":
    """A 5-page stand-in for the real bundle: one ToC page, then two 2-page CVs,
    with an embedded outline like the ATS produces.
    """
    doc = fitz.open()
    toc_page = doc.new_page()
    toc_page.insert_text((72, 72), "Table of Contents\nCandidate Name\nCandidate ID\n"
                                   "1. Thandeka Mokoena\nC01234567\n"
                                   "2. Brian Thato Thato\nC00998877\n")
    for name in ("Thandeka Mokoena is a service-desk analyst at Acme.",
                 "Brian Thato Manchidi worked in call-centre operations."):
        p1 = doc.new_page()
        p1.insert_text((72, 72), name + "\n" + ("word " * 60))
        doc.new_page().insert_text((72, 72), "Experience continued. " + ("detail " * 40))
    doc.set_toc([[1, "Thandeka Mokoena", 2], [1, "Brian Thato Thato", 4]])
    return doc


def test_parse_text_toc_reads_ordinal_name_and_id():
    rows = _parse_text_toc(_make_bundle(), first_body_page=2)
    assert rows == [(1, "Thandeka Mokoena", "C01234567"), (2, "Brian Thato Thato", "C00998877")]


def test_split_by_contents_uses_outline_for_page_ranges():
    entries = _split_by_contents(_make_bundle())
    assert len(entries) == 2
    assert entries[0]["name"] == "Thandeka Mokoena"
    assert entries[0]["external_ref"] == "C01234567"
    assert (entries[0]["page_start"], entries[0]["page_end"]) == (1, 2)   # 0-indexed, inclusive
    assert (entries[1]["page_start"], entries[1]["page_end"]) == (3, 4)


def test_split_by_contents_without_an_outline_returns_one_unsplit_entry_per_row():
    doc = _make_bundle()
    doc.set_toc([])  # strip the outline
    entries = _split_by_contents(doc)
    assert [e["external_ref"] for e in entries] == ["C01234567", "C00998877"]
    assert all(e.get("unsplit") for e in entries)


def test_body_name_matches_accepts_the_matching_cv():
    assert _body_name_matches("Thandeka Mokoena\nService desk analyst, Acme Corp.", "Thandeka Mokoena")


def test_body_name_matches_flags_a_changed_surname():
    # Screening_Report.md #22: ToC "Eshaul Krishnalall" vs CV "Eshaul Ramsarup"
    assert not _body_name_matches("Eshaul Ramsarup\nIT support technician.", "Eshaul Krishnalall")


def test_body_name_matches_flags_a_placeholder_toc_surname():
    # #20: ToC "Brian Thato Thato" vs CV "Brian Thato Manchidi"
    assert not _body_name_matches("CONTACT\nBrian Thato Manchidi\nCenturion, Gauteng", "Brian Thato Thato")


def test_body_name_matches_tolerates_an_ocr_typo():
    # #31: OCR read "Simagele" for "Simangele" — same person, not a mismatch
    assert _body_name_matches("Simagele Mabusela\nService Desk Agent", "Simangele Mabusela")


def test_body_name_matches_tolerates_a_cv_prefix_and_hyphenated_surname():
    assert _body_name_matches("CV Jacques Kisala-Mapila\nIT Technician", "JACQUES KISALA-MAPILA")


def test_body_name_matches_is_lenient_when_the_header_is_fragmented():
    # OCR split the name across lines — don't cry wolf
    assert _body_name_matches("MANDLENKO\nSI\nNDLOVU\nTechnical Support Consultant", "Mandlenkosi Clinton Ndlovu")


def test_text_quality_score_ranks_clean_text_above_ocr_garble():
    clean = ("Thandeka Mokoena is a service desk analyst with four years of "
             "experience supporting Windows desktops and point of sale terminals "
             "for a national retail bank.") * 3
    garble = "T h a n d k a  M oko na  I evel  suppport  lD Numbr  x25 Digi net  @@ 1 l 0"
    assert _text_quality_score(clean) > 70
    assert _text_quality_score(garble) < 45
    assert _text_quality_score("") == 0
