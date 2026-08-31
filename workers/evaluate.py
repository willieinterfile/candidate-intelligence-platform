"""Blind scoring of one candidate against an approved rubric.

The full sift path is wired: assemble the candidate's evidence text from the
Extraction(s), redact it, call the gateway, validate the response schema, write
the append-only Assessment row + audit event, and compute the band. A live model
key (or GATEWAY_DRY_RUN) is all that is needed to run it.
"""
from __future__ import annotations

import uuid

from app import audit
from app.assessments import Assessment
from app.candidates import Candidate
from app.extractions import Extraction
from app.rubrics import Rubric
from gateway.redaction import redact
from gateway.schemas import SiftAssessment
from workers.common import db_session, gateway


async def evaluate_candidate(ctx, candidate_id: str, rubric_id: str, stage: str = "sift") -> dict:
    with db_session() as db:
        cand = db.get(Candidate, uuid.UUID(candidate_id))
        rubric = db.get(Rubric, uuid.UUID(rubric_id))
        if rubric.status != "approved":
            raise RuntimeError("refusing to score against a non-approved rubric (invariant 6)")

        extractions = db.query(Extraction).filter(Extraction.candidate_id == cand.id).all()
        evidence_text, doc_ids = _assemble_evidence(extractions)

        # Redact BEFORE building the payload (invariant 3).
        known = {cand.display_name: "Candidate A"}
        red = redact(evidence_text, known_identifiers=known)

        instructions = _render_rubric(rubric.content)
        result = gateway.complete_json(
            prompt_name="sift.v1",
            schema=SiftAssessment,
            redacted_content=red.text,
            variables={"instructions": instructions},
        )
        parsed: SiftAssessment = result.parsed  # type: ignore[assignment]

        if not parsed.has_citations():
            audit.record(db, action="assessment.flag", entity_type="candidate", entity_id=cand.id,
                         detail="scores without citations — routing to manual review")

        # Every cited document must be one we actually supplied (invariant 5 — a
        # citation to an unknown document is a fabrication, not evidence).
        known_docs = set(doc_ids)
        cited = {r.document_id for s in parsed.criterion_scores for r in s.evidence_refs}
        cited |= {r.document_id for m in parsed.mandatory_checks for r in m.evidence_refs}
        stray = cited - known_docs
        if stray:
            audit.record(db, action="assessment.flag", entity_type="candidate", entity_id=cand.id,
                         detail=f"evidence cites unknown document(s) {sorted(stray)} — manual review")

        weighted, band = _score_and_band(parsed, rubric.content)

        # Supersede the previous assessment at this stage, if any (append-only).
        prev = (db.query(Assessment)
                .filter(Assessment.candidate_id == cand.id, Assessment.stage == stage)
                .order_by(Assessment.created_at.desc()).first())

        a = Assessment(
            requisition_id=cand.requisition_id,
            candidate_id=cand.id,
            stage=stage,
            rubric_id=rubric.id,
            supersedes_id=prev.id if prev else None,
            mandatory_checks=[m.model_dump() for m in parsed.mandatory_checks],
            criterion_scores=[c.model_dump() for c in parsed.criterion_scores],
            weighted_score=weighted,
            band=band,
            summary=parsed.summary,
            model_id=result.model_id,
            prompt_version=result.prompt_version,
        )
        db.add(a)
        db.flush()
        audit.record(
            db, action="gateway.call", entity_type="assessment", entity_id=a.id,
            payload={"prompt_version": result.prompt_version, "model": result.model_id,
                     "in_tokens": result.input_tokens, "out_tokens": result.output_tokens,
                     "cost_usd": result.cost_usd, "cached": result.cached,
                     "evidence_doc_ids": doc_ids},
            detail=f"{stage} score for candidate {cand.id}: band={band}",
        )
    return {"assessment_id": str(a.id), "band": band, "weighted_score": float(weighted or 0)}


# --- helpers ----------------------------------------------------------

def _assemble_evidence(extractions: list[Extraction]) -> tuple[str, list[str]]:
    """Turn the structured Extraction(s) for this candidate into the text block
    the sift model reads, tagging each section with its document_id so every
    score can cite it (invariant 5).

    For the sift there is one 'cv_profile' extraction. Transcript / OAD evidence
    (later stages) is not assembled here yet.

    Returns ``(evidence_text, document_ids)`` — the ids are the documents the
    model is allowed to cite.
    """
    blocks: list[str] = []
    doc_ids: list[str] = []
    for ex in extractions:
        if ex.kind != "cv_profile":
            continue  # TODO (Phase 2/3): transcript_evidence, oad_report
        doc_id = str(ex.document_id)
        blocks.append(_render_cv_profile(doc_id, ex.data or {}, ex.provenance or [],
                                         ocr_used=bool(ex.ocr_used)))
        if doc_id not in doc_ids:
            doc_ids.append(doc_id)

    if not blocks:
        # A resolved candidate should always have a usable cv_profile; if not,
        # this is a "route to a person", not something to score.
        raise ValueError("no CV profile evidence to score — route to manual review")
    return "\n\n".join(blocks), doc_ids


def _render_cv_profile(doc_id: str, data: dict, provenance: list[dict], *, ocr_used: bool) -> str:
    """One cv_profile Extraction -> a labelled, citable text block.

    `data` is ``CvProfile.model_dump(exclude={"provenance"})``; `provenance` is
    the list of ``{field, page, quote}`` entries stored alongside it.
    """
    def _val(x, empty: str = "not stated") -> str:
        return str(x).strip() if x not in (None, "", []) else empty

    matric = data.get("matric")
    matric_str = "yes" if matric is True else "no" if matric is False else "not stated"
    years = data.get("total_years_experience")
    years_str = f"{years:g} years" if isinstance(years, (int, float)) else "not estimated"

    lines = [
        f"### Candidate CV  —  document_id: {doc_id}"
        + ("   (text recovered by OCR — expect some noise)" if ocr_used else ""),
        "",
        f"Location: {_val(data.get('location'))}",
        f"Matric / Grade 12: {matric_str}",
        f"Approx. total professional experience: {years_str}",
        f"SQL / database evidence: {_val(data.get('sql_evidence'), 'none')}",
        "",
        "Education:",
    ]
    education = data.get("education") or []
    if education:
        for e in education:
            qual = _val(e.get("qualification"), "qualification not named")
            inst = _val(e.get("institution"), "institution not named")
            done = _val(e.get("completed"), "date not stated")
            lines.append(f"  - {qual} — {inst} ({done})")
    else:
        lines.append("  - none recorded")

    lines += ["", "Work history (as listed on the CV):"]
    work = data.get("work_history") or []
    if work:
        for w in work:
            title = _val(w.get("title"), "role not named")
            employer = _val(w.get("employer"), "employer not named")
            start, end = _val(w.get("start"), "?"), _val(w.get("end"), "?")
            current = " [current]" if w.get("is_current") else ""
            lines.append(f"  - {title}, {employer} ({start} – {end}){current}")
            if w.get("summary"):
                lines.append(f"    {str(w['summary']).strip()}")
    else:
        lines.append("  - none recorded")

    lines += [
        "",
        f"Skills: {', '.join(data.get('skills') or []) or 'none listed'}",
        f"Certifications: {', '.join(data.get('certifications') or []) or 'none listed'}",
        f"Languages: {', '.join(data.get('languages') or []) or 'none listed'}",
    ]
    if data.get("notes"):
        lines += ["", f"Notes from CV parsing (flags, not judgements): {str(data['notes']).strip()}"]

    if provenance:
        lines += ["", "Verbatim source spans you may quote in evidence_refs (field — page — quote):"]
        for p in provenance:
            page = p.get("page")
            page_str = f"p{page}" if page is not None else "p?"
            quote = str(p.get("quote", "")).strip()
            if quote:
                lines.append(f"  - {_val(p.get('field'), '?')} — {page_str} — \"{quote}\"")

    return "\n".join(lines)


def _render_rubric(content: dict) -> str:
    """Flatten the rubric dict into the instruction text the sift prompt expects:
    mandatory requirements with their fail_if / verdict guidance, then the
    weighted criteria with scoring guidance, then the bands."""
    lines = ["## Mandatory requirements"]
    for m in content.get("mandatory", []):
        lines.append(f"- [{m['key']}] {m['text']}")
        if m.get("fail_if"):
            lines.append(f"    fail_if: {m['fail_if']}")
        if m.get("verdict_guidance"):
            lines.append(f"    guidance: {m['verdict_guidance']}")
    lines.append("\n## Weighted criteria (score 1-5)")
    for c in content.get("criteria", []):
        lines.append(f"- [{c['key']}] (weight {c.get('weight', 1)}) {c['text']}")
        if c.get("note"):
            lines.append(f"    note: {c['note']}")
    bands = content.get("bands")
    if bands:
        lines.append("\n## Bands")
        if isinstance(bands, dict):
            lines.extend(f"- {k}: {v}" for k, v in bands.items())
        else:
            lines.append(str(bands))
    return "\n".join(lines)


def _score_and_band(parsed: SiftAssessment, content: dict) -> tuple[float | None, str]:
    if any(m.verdict == "fail" for m in parsed.mandatory_checks):
        return None, "do_not_advance"
    crit_weights = {c["key"]: c.get("weight", 1) for c in content.get("criteria", [])}
    num = den = 0.0
    for cs in parsed.criterion_scores:
        w = crit_weights.get(cs.criterion, 1)
        num += cs.score * w
        den += w
    weighted = round(num / den, 2) if den else None

    if any(m.verdict == "uncertain" for m in parsed.mandatory_checks):
        return weighted, "borderline"
    if weighted is None:
        return None, "manual_review"
    if weighted >= 3.5:
        return weighted, "advance"
    if weighted >= 2.8:
        return weighted, "borderline"
    return weighted, "do_not_advance"
