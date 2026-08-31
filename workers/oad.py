"""OAD Survey PDF parser — Phase 3. Scaffold.

Full spec: platform/docs/oad-parsing.md. The report is a consistent 9-page
layout with a text layer; only the page-2 trait CHART values are image-only.
Prefer a Harris data feed for the trait scores; this parser is the fallback.

OAD measures behaviour / temperament, NOT skill. The extraction carries that
caveat; downstream it may only adjust confidence on FIT criteria.
"""
from __future__ import annotations

import re
import uuid

import fitz

from app import audit
from app.documents import Document, get_object
from app.extractions import Extraction
from workers.common import db_session, gateway

_SECTIONS = ["Summary", "Work Environment Needs", "Motivating Needs",
             "Traits", "Perceived Job Behaviors", "Work Environment & Motivating Needs"]


async def parse_oad(ctx, document_id: str) -> dict:
    with db_session() as db:
        doc = db.get(Document, uuid.UUID(document_id))
        pdf = get_object(doc.storage_key)
        d = fitz.open(stream=pdf, filetype="pdf")

        pages = [p.get_text() for p in d]
        survey_id = _first_match(r"#(\d{6,})", "".join(pages[:2]))
        header = _parse_header_block(pages[1] if len(pages) > 1 else "")
        pattern = _first_match(r"TRAITS\s*-\s*([A-Z][A-Z-]*)", pages[1] if len(pages) > 1 else "")
        quadrant = _first_match(r"QUADRANT\s*-\s*([A-Z]+)", pages[1] if len(pages) > 1 else "")
        vls = re.findall(r"VL\s*=\s*(\d+)", pages[1] if len(pages) > 1 else "")

        # trait chart values: prefer a Harris feed keyed on survey_id; else vision.
        traits = _trait_scores_from_feed(survey_id)
        if traits is None:
            traits = _trait_scores_from_chart_image(d)   # STUB: crop page 2, gateway vision call

        data = {
            "survey_id": survey_id,
            **header,
            "trait_pattern": pattern,
            "quadrant": quadrant,
            "traits_versatility_level": int(vls[0]) if len(vls) > 0 else None,
            "job_behaviors_versatility_level": int(vls[1]) if len(vls) > 1 else None,
            "traits": (traits or {}).get("traits"),
            "job_behaviors": (traits or {}).get("job_behaviors"),
            "summary_bullets": _bullets_between(pages, "Summary", "Work Environment Needs"),
            "work_environment_needs": _bullets_between(pages, "Work Environment Needs", "Motivating Needs"),
            "motivating_needs": _bullets_between(pages, "Motivating Needs", "Traits"),
            "traits_narrative": _paragraphs_between(pages, "Traits", "Perceived Job Behaviors"),
            "job_behaviors_narrative": _paragraphs_between(pages, "Perceived Job Behaviors",
                                                          "Work Environment & Motivating Needs"),
            "measures": "behaviour/temperament only — not skill, education or intelligence",
        }
        tvl, jvl = data["traits_versatility_level"], data["job_behaviors_versatility_level"]
        data["versatility_gap"] = (tvl - jvl) if (tvl is not None and jvl is not None) else None
        data["job_pattern_mismatch"] = None  # set by comparing header job_code to the requisition's OAD pattern

        # candidate link: caller sets doc.candidate_id when uploading the OAD PDF
        ex = Extraction(document_id=doc.id, candidate_id=doc.candidate_id,
                        kind="oad_report", status="ok" if traits else "partial", data=data)
        db.add(ex)
        db.flush()
        audit.record(db, action="oad.parse", entity_type="extraction", entity_id=ex.id,
                     detail=f"survey {survey_id}; pattern {pattern}/{quadrant}; "
                            f"trait scores {'from feed' if _trait_scores_from_feed(survey_id) else 'need verification'}")
    return {"extraction_id": str(ex.id), "status": ex.status}


# --- helpers ---------------------------------------------------------

def _first_match(pat: str, text: str) -> str | None:
    m = re.search(pat, text)
    return m.group(1) if m else None


def _parse_header_block(page2: str) -> dict:
    fields = {
        "date_completed": r"Date completed:\s*(.+)",
        "admin_type": r"Type:\s*(\w+)",
        "position_current": r"Current Position:\s*(.+)",
        "survey_language": r"Survey taken in:\s*(\w+)",
        "job_title": r"Job title:\s*(.+)",
        "job_code": r"Job code:\s*(.+)",
        "department": r"Department/Division:\s*(.+)",
        "company": r"Company:\s*(.+)",
        "location": r"Location:\s*(.+)",
    }
    return {k: (_first_match(v, page2) or "").strip() for k, v in fields.items()}


def _bullets_between(pages: list[str], start: str, end: str) -> list[str]:
    """STUB. Slice the concatenated text between the two blue headings, split into
    bullet lines, drop the repeated name/id header + 'Page X of 9' footer."""
    raise NotImplementedError("section slicing — see docs/oad-parsing.md step 1,5")


def _paragraphs_between(pages: list[str], start: str, end: str) -> list[dict]:
    raise NotImplementedError("section slicing for narrative — drop the identical italic preamble")


def _trait_scores_from_feed(survey_id: str | None) -> dict | None:
    """Return {'traits': {...}, 'job_behaviors': {...}} from a Harris export if
    one is configured, else None. Preferred path — no image leaves the box."""
    return None


def _trait_scores_from_chart_image(d: "fitz.Document") -> dict | None:
    """STUB. Crop page 2 to the two chart rectangles (fixed layout, no name in
    the crop), send the crop to gateway with prompts/oad_chart.v1.md, validate."""
    raise NotImplementedError("wire the page-2 chart-crop vision read")
