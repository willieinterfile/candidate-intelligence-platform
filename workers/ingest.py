"""Ingestion workers.

parse_job_spec  : job spec PDF -> draft Rubric (mandatory + weighted criteria)
ingest_bundle   : combined CV PDF -> per-candidate documents + profiles

`ingest_bundle` and its helpers are implemented against the real DHA bundle
(215pp, 68 candidates, an embedded PDF outline, a text "Table of Contents" on the
first pages, 4 image-only CVs, 3 ToC/CV name divergences, 2 duplicated CVs).
`../../Screening_Report.md` is the reference for what "good" output looks like.

`parse_job_spec` calls the rubric.v1 prompt to draft a Rubric from the job spec;
the hiring manager then edits and approves it (rubrics.approve).
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import tempfile
import unicodedata
import uuid
from pathlib import Path

import fitz  # PyMuPDF

from app import audit
from app.candidates import Candidate
from app.documents import Document, get_object, put_object
from app.extractions import Extraction
from app.requisitions import JobSpecDocument, Requisition
from app.rubrics import Rubric
from workers.common import db_session, gateway
from gateway.redaction import redact
from gateway.schemas import CvProfile, RubricDraft

# Below this many characters of trustworthy text, a per-candidate CV is treated
# as unreadable and routed to manual review rather than scored.
_MIN_READABLE_CHARS = 250
# Embedded text at or above this quality score is used as-is; below it we OCR.
_OCR_QUALITY_FLOOR = 55
_OCRMYPDF_TIMEOUT = 300


# --------------------------------------------------------------------------
async def parse_job_spec(ctx, requisition_id: str, spec_id: str) -> dict:
    """Job spec PDF -> a DRAFT Rubric (mandatory gates + weighted criteria) via
    the rubric.v1 prompt. The draft is `status="draft"` — a hiring manager edits
    it and calls rubrics.approve(), which is the checkpoint that gates scoring
    (invariant 6). For the DHA pilot, config/rubric.dha-consultant.yml is the
    hand-authored equivalent.
    """
    with db_session() as db:
        spec = db.get(JobSpecDocument, uuid.UUID(spec_id))
        req = db.get(Requisition, uuid.UUID(requisition_id))
        text = _pdf_text(get_object(spec.storage_key))
        spec.extracted_text = text

        # A job description is not candidate PII, but it can carry a recruiter's
        # email / phone — strip those before the payload is built (invariant 3).
        red = redact(text)
        result = gateway.complete_json(
            prompt_name="rubric.v1",
            schema=RubricDraft,
            redacted_content=red.text,
        )
        draft: RubricDraft = result.parsed  # type: ignore[assignment]

        # Re-parsing forks a new draft version rather than piling up v1 rows.
        prev = (db.query(Rubric).filter(Rubric.requisition_id == req.id)
                .order_by(Rubric.version.desc()).first())
        if prev and prev.status == "draft":
            prev.status = "superseded"
        version = (prev.version + 1) if prev else 1

        rubric = Rubric(requisition_id=req.id, version=version, status="draft",
                        content=draft.model_dump())
        db.add(rubric)
        db.flush()
        audit.record(
            db, action="rubric.parse", entity_type="rubric", entity_id=rubric.id,
            payload={"prompt_version": result.prompt_version, "model": result.model_id,
                     "in_tokens": result.input_tokens, "out_tokens": result.output_tokens,
                     "cost_usd": result.cost_usd, "cached": result.cached},
            detail=(f"v{version} draft from job spec: {len(draft.mandatory)} mandatory, "
                    f"{len(draft.criteria)} criteria — awaiting hiring-manager edit + approval"),
        )
        req.status = "rubric_review"
    return {"rubric_id": str(rubric.id), "version": version, "status": "draft",
            "mandatory": len(draft.mandatory), "criteria": len(draft.criteria),
            "dry_run": result.dry_run}


# --------------------------------------------------------------------------
async def ingest_bundle(ctx, requisition_id: str, document_id: str) -> dict:
    with db_session() as db:
        bundle = db.get(Document, uuid.UUID(document_id))
        req = db.get(Requisition, uuid.UUID(requisition_id))
        pdf_bytes = get_object(bundle.storage_key)
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")

        entries = _split_by_contents(doc)
        results = {"total": len(entries), "resolved": 0, "needs_manual_review": 0, "duplicates": 0}
        seen_hashes: dict[str, uuid.UUID] = {}

        for entry in entries:
            sub_pdf = _extract_pages(doc, entry["page_start"], entry["page_end"])
            content_hash = hashlib.sha256(sub_pdf).hexdigest()
            text, ocr_conf, ocr_used = _text_or_ocr(sub_pdf)

            cand = Candidate(
                requisition_id=req.id,
                display_name=entry["name"],
                external_ref=entry.get("external_ref"),
                identity_status="resolved",
            )

            reason = None
            if len((text or "").strip()) < _MIN_READABLE_CHARS:
                cand.identity_status = "unreadable"
                reason = "no readable CV text (image-only scan)"
            elif content_hash in seen_hashes:
                cand.identity_status = "needs_confirmation"
                reason = f"identical CV content to candidate {seen_hashes[content_hash]}"
                results["duplicates"] += 1
            elif not _body_name_matches(text, entry["name"]):
                cand.identity_status = "needs_confirmation"
                reason = f"CV body name differs from the contents-list name '{entry['name']}'"

            if cand.identity_status == "resolved":
                results["resolved"] += 1
            else:
                results["needs_manual_review"] += 1

            db.add(cand)
            db.flush()
            seen_hashes.setdefault(content_hash, cand.id)

            key = f"requisitions/{req.id}/cv/{cand.id}.pdf"
            put_object(key, sub_pdf, "application/pdf")
            cv_doc = Document(
                requisition_id=req.id, candidate_id=cand.id, doc_type="cv",
                filename=f"{entry['name']}.pdf", storage_key=key,
                content_hash=content_hash, ocr_confidence=ocr_conf,
                ingest_status="ok" if cand.identity_status == "resolved" else "needs_manual_review",
            )
            db.add(cv_doc)
            db.flush()

            if reason:
                audit.record(db, action="ingest.manual_review", entity_type="candidate",
                             entity_id=cand.id, detail=reason)

            if cand.identity_status in ("resolved", "needs_confirmation") and \
                    len((text or "").strip()) >= _MIN_READABLE_CHARS:
                result = _extract_profile(text, str(cv_doc.id), entry["name"])
                profile: CvProfile = result.parsed  # type: ignore[assignment]
                thin = profile.is_thin() and not result.dry_run
                ex = Extraction(
                    document_id=cv_doc.id, candidate_id=cand.id, kind="cv_profile",
                    status="ok" if not thin else "partial",
                    ocr_used=ocr_used,
                    data=profile.model_dump(exclude={"provenance"}),
                    provenance=[p.model_dump() for p in profile.provenance],
                )
                db.add(ex)
                db.flush()
                if thin and cand.identity_status == "resolved":
                    cand.identity_status = "needs_confirmation"
                    cv_doc.ingest_status = "needs_manual_review"
                    results["resolved"] -= 1
                    results["needs_manual_review"] += 1
                    audit.record(db, action="ingest.manual_review", entity_type="candidate",
                                 entity_id=cand.id,
                                 detail="CV parsed but yielded no work history or education")

        bundle.ingest_status = "ok"
        req.status = "rubric_review" if req.approved_rubric_id is None else "scoring"
        audit.record(db, action="ingest.bundle", entity_type="document", entity_id=bundle.id,
                     detail=(f"{results['resolved']} resolved, "
                             f"{results['needs_manual_review']} to manual review "
                             f"({results['duplicates']} duplicate CVs)"))
    return results


# --------------------------------------------------------------------------
# helpers

def _pdf_text(pdf_bytes: bytes) -> str:
    d = fitz.open(stream=pdf_bytes, filetype="pdf")
    return "\n".join(p.get_text() for p in d)


def _split_by_contents(doc: "fitz.Document") -> list[dict]:
    """Locate each candidate's page range and external reference.

    Primary source is the embedded PDF outline (`doc.get_toc()`) — the ATS writes
    one level-1 bookmark per candidate, in order, pointing at the first page of
    that CV. The outline has no candidate ID, so the text "Table of Contents"
    pages (rows of ``<n>. <name>`` then ``<candidate id>``) are parsed in parallel
    and zipped positionally.

    Falls back to the text ToC alone (page ranges unknown → whole remaining
    bundle as one entry, flagged) only if the outline is missing.

    Return: ``[{name, external_ref, page_start, page_end}]`` with 0-indexed,
    inclusive page bounds.
    """
    outline = [(lvl, title, pg) for lvl, title, pg in doc.get_toc(simple=True) if lvl == 1]
    toc_rows = _parse_text_toc(doc, first_body_page=outline[0][2] if outline else 3)

    if not outline:
        # No bookmarks — we can still name the candidates but not split them.
        return [{
            "name": name, "external_ref": cid,
            "page_start": 0, "page_end": doc.page_count - 1, "unsplit": True,
        } for _, name, cid in toc_rows] or [{
            "name": "unknown", "external_ref": None,
            "page_start": 0, "page_end": doc.page_count - 1, "unsplit": True,
        }]

    entries: list[dict] = []
    for i, (_, outline_name, start_1) in enumerate(outline):
        end_1 = outline[i + 1][2] - 1 if i + 1 < len(outline) else doc.page_count
        row = toc_rows[i] if i < len(toc_rows) else None
        name = (row[1] if row else outline_name).strip()
        entries.append({
            "name": name,
            "external_ref": row[2] if row else None,
            "page_start": max(0, start_1 - 1),
            "page_end": max(0, end_1 - 1),
        })
    return entries


_TOC_NUM = re.compile(r"^\s*(\d{1,3})\.\s+(.+?)\s*$")
_TOC_ID = re.compile(r"^\s*([A-Z]\d{5,})\s*$")


def _parse_text_toc(doc: "fitz.Document", first_body_page: int) -> list[tuple[int, str, str]]:
    """Rows from the leading text ToC: ``[(ordinal, name, candidate_id)]``."""
    text = "\n".join(doc[p].get_text() for p in range(min(first_body_page, doc.page_count)))
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    rows: list[tuple[int, str, str]] = []
    i = 0
    while i < len(lines) - 1:
        m = _TOC_NUM.match(lines[i])
        mid = _TOC_ID.match(lines[i + 1])
        if m and mid:
            rows.append((int(m.group(1)), m.group(2).strip(), mid.group(1)))
            i += 2
        else:
            i += 1
    return rows


def _extract_pages(doc: "fitz.Document", start: int, end: int) -> bytes:
    out = fitz.open()
    out.insert_pdf(doc, from_page=start, to_page=end)
    return out.tobytes()


def _text_or_ocr(pdf_bytes: bytes) -> tuple[str, int | None, bool]:
    """Return ``(text, ocr_confidence | None, ocr_used)``.

    Uses the embedded text layer when it is present and clean. Otherwise runs the
    pages through ``ocrmypdf --force-ocr`` and reads the sidecar text. If
    ``ocrmypdf`` is unavailable or fails, returns whatever embedded text there was
    so the caller can route the candidate to manual review.
    """
    embedded = _pdf_text(pdf_bytes)
    if len(embedded.strip()) >= 400 and _text_quality_score(embedded) >= _OCR_QUALITY_FLOOR:
        return embedded, None, False

    try:
        with tempfile.TemporaryDirectory() as td:
            src, dst, side = Path(td) / "in.pdf", Path(td) / "out.pdf", Path(td) / "text.txt"
            src.write_bytes(pdf_bytes)
            subprocess.run(
                ["ocrmypdf", "--force-ocr", "--quiet", "--sidecar", str(side), str(src), str(dst)],
                check=True, capture_output=True, timeout=_OCRMYPDF_TIMEOUT,
            )
            ocr_text = side.read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return embedded, None, False

    # Keep whichever read is better — a partial embedded layer can beat a poor OCR.
    if _text_quality_score(embedded) > _text_quality_score(ocr_text) and len(embedded.strip()) > 400:
        return embedded, None, False
    return ocr_text, _text_quality_score(ocr_text), True


_WORD = re.compile(r"[A-Za-z][A-Za-z'-]+")


def _text_quality_score(text: str) -> int:
    """Heuristic 0-100 proxy for how clean extracted/OCR'd text is.

    Not a Tesseract confidence — a cheap readability check: how much of the text
    is word-shaped, and how many lines carry a few real words. Used both to
    decide whether to OCR and as the stored ``ocr_confidence``.
    """
    stripped = text.strip()
    if len(stripped) < 40:
        return 0
    tokens = stripped.split()
    if not tokens:
        return 0
    wordlike = sum(1 for t in tokens if _WORD.fullmatch(t.strip(".,:;()[]/")))
    word_ratio = wordlike / len(tokens)

    lines = [ln for ln in stripped.splitlines() if ln.strip()]
    good_lines = sum(1 for ln in lines if len(_WORD.findall(ln)) >= 3)
    line_ratio = good_lines / len(lines) if lines else 0

    singles = sum(1 for t in tokens if len(t) == 1)
    single_penalty = min(0.4, singles / len(tokens))

    score = (0.6 * word_ratio + 0.4 * line_ratio - single_penalty) * 100
    return max(0, min(100, round(score)))


def _norm_tokens(name: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.findall(r"[a-z]{2,}", folded.lower())


_HONORIFICS = {"ms", "mr", "mrs", "dr", "miss", "prof", "mev", "mnr", "cv"}
# Words that mean a line is a heading / job title, not a person's name.
_NOT_A_NAME = {
    "curriculum", "vitae", "resume", "profile", "professional", "personal",
    "details", "contact", "summary", "objective", "experience", "education",
    "skills", "references", "declaration", "address", "phone", "email",
    "support", "agent", "consultant", "analyst", "engineer", "specialist",
    "technician", "technical", "customer", "service", "operations", "manager",
    "officer", "administrator", "coordinator", "representative", "champion",
    "unemployed", "johannesburg", "pretoria", "durban", "cape", "town",
    "gauteng", "sandton", "roodepoort", "tembisa", "soweto",
}


def _probable_body_name(text: str) -> list[str] | None:
    """The candidate's name as written at the top of their CV, or None if no
    well-formed name line is found in the first few lines (merged / fragmented
    headers, or the CV opening on a job title)."""
    for raw in [ln.strip() for ln in text[:600].splitlines() if ln.strip()][:12]:
        toks = raw.split()
        while toks and toks[0].strip(".").lower() in _HONORIFICS:
            toks = toks[1:]
        if not 2 <= len(toks) <= 4:
            continue
        if not all(re.fullmatch(r"[A-Za-z][A-Za-z.'-]*", t) for t in toks):
            continue
        norm = _norm_tokens(" ".join(toks))   # splits hyphens, drops single letters
        if any(n in _NOT_A_NAME for n in norm):
            continue
        if len(norm) >= 2:
            return norm
    return None


def _levenshtein_le(a: str, b: str, limit: int) -> bool:
    """True if edit distance(a, b) <= limit. Tolerates OCR single-character slips
    ("simagele" for "simangele") without matching genuinely different names."""
    if abs(len(a) - len(b)) > limit:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1] <= limit


def _name_part_known(part: str, expected: set[str]) -> bool:
    if part in expected:
        return True
    tol = 1 if len(part) <= 6 else 2
    return any(_levenshtein_le(part, e, tol) for e in expected)


def _body_name_matches(text: str, contents_name: str) -> bool:
    """True if the CV body is consistent with the contents-list name.

    Conservative: only contradicts when a clean name line at the top of the CV
    has a first or last name absent from the contents-list name (the divergences
    the manual run caught, e.g. "Eshaul Krishnalall" vs "Eshaul Ramsarup",
    "Brian Thato Thato" vs "Brian Thato Manchidi"). Fragmented or missing headers,
    and OCR typos, are treated as a match — a person still reviews the shortlist.
    A miss here only routes to manual review; it never drops a candidate.
    """
    expected = set(_norm_tokens(contents_name))
    body = _probable_body_name(text)
    if not expected or not body:
        return True
    if not any(_name_part_known(p, expected) for p in body):
        return True  # we probably didn't actually find the name — don't cry wolf
    return _name_part_known(body[0], expected) and _name_part_known(body[-1], expected)


def _name_variants(text: str, contents_name: str) -> set[str]:
    """Multi-word name strings to redact besides the contents-list name — chiefly
    the name line as written at the top of the CV, which is often spelled or
    abbreviated differently ("Perysha Karabo Mosia" vs "Perysha K. Mosia").
    Only whole name phrases, never bare given names (those collide with ordinary
    words). A backstop — Phase 1 adds an NER pass (see gateway/redaction.py).
    """
    variants: set[str] = set()
    for raw in [ln.strip() for ln in text[:600].splitlines() if ln.strip()][:12]:
        toks = raw.split()
        while toks and toks[0].strip(".").lower() in _HONORIFICS:
            toks = toks[1:]
        if 2 <= len(toks) <= 4 and all(re.fullmatch(r"[A-Za-z][A-Za-z.'-]*", t) for t in toks):
            norm = _norm_tokens(" ".join(toks))
            if norm and not any(n in _NOT_A_NAME for n in norm):
                variants.add(" ".join(toks))
    return variants


def _extract_profile(text: str, document_id: str, contents_name: str):
    """Redact, then one gateway call -> structured CV profile with provenance.
    Returns the full GatewayResult so the caller can see `dry_run`."""
    known = {contents_name: "Candidate A"}
    for variant in _name_variants(text, contents_name):
        known[variant] = "Candidate A"
    red = redact(text, known_identifiers=known)
    return gateway.complete_json(
        prompt_name="cv_profile.v1",
        schema=CvProfile,
        redacted_content=red.text,
        variables={"instructions": f"document_id for every provenance entry: {document_id}"},
    )
