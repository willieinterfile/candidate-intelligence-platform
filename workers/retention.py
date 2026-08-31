"""Retention worker — runs daily (see workers/settings.py cron).

Reads config/retention.yml, finds records past their period (+ grace) and deletes
them, writing every action to the audit log.

`dry_run: true` in the config (the default — assumed even if the key is absent)
makes the worker report what it *would* delete without touching anything. Flip it
to false only once legal + HR have signed the policy off (the config file says as
much).

What the cron acts on (the four rules with a numeric `keep_for` and `then: delete`):
  - unsuccessful_candidate_documents      : Document rows + their Extractions +
                                            the storage objects, for not-hired candidates
  - unsuccessful_candidate_decision_record: Assessment + HumanReview rows for
                                            not-hired candidates
  - audit_log                             : AuditEvent rows past 7 years
  - ee_data                              : ee.ee_records past 5 years

Deliberately NOT handled here:
  - the `decision` / `rubric_version` record types in the decision-record rule —
    a Decision or Rubric is requisition-scoped, and can still be the trail for a
    *hired* peer; expire them at requisition close-out, not per candidate
  - event-driven rules (successful_candidate, interview_audio, consent_records) —
    handled where those events happen
  - per-record legal hold — no hold flag exists on any model yet
  - a candidate's early-deletion request (POPIA s24) — a separate request-driven
    flow; `early_deletion_exceptions` in the config belongs to that path
  - scrubbing Candidate.display_name once the source docs are gone
"""
from __future__ import annotations

import datetime as dt

import yaml
from sqlalchemy import text

from app import audit
from app.assessments import Assessment, HumanReview
from app.audit import AuditEvent
from app.candidates import Candidate
from app.config import settings
from app.documents import Document, delete_object
from app.extractions import Extraction
from workers.common import db_session


def _load() -> dict:
    with open(settings.cip_retention_config, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _period_to_timedelta(value: str) -> dt.timedelta | None:
    """'12 months' / '3 years' / '14 days' -> timedelta. None for the word
    triggers (until_transcript_verified, as_long_as_any_related_record_exists...)."""
    parts = str(value).strip().lower().split()
    if len(parts) == 2 and parts[0].isdigit():
        n = int(parts[0])
        if parts[1].startswith("month"):
            return dt.timedelta(days=30 * n)
        if parts[1].startswith("year"):
            return dt.timedelta(days=365 * n)
        if parts[1].startswith("day"):
            return dt.timedelta(days=n)
    return None


def _handler_for(rule: dict) -> str | None:
    """Which delete routine (if any) the cron runs for a rule. None => the cron
    does not act on this rule (event-driven, or requisition-scoped / deferred)."""
    if rule.get("then") != "delete":
        return None                       # transfer_* / delete_with_last_* are event-driven
    applies = rule.get("applies_to", {})
    if applies.get("document_type"):
        return "documents"
    record_types = set(applies.get("record_type", []))
    if record_types == {"audit_event"}:
        return "audit_events"
    if record_types == {"ee_record"}:
        return "ee_records"
    if record_types & {"assessment", "review"}:
        return "decision_records"
    return None


async def run_retention(ctx) -> dict:
    cfg = _load()
    grace = dt.timedelta(days=cfg.get("deletion_grace_days", 14))
    dry_run = bool(cfg.get("dry_run", True))
    now = dt.datetime.now(dt.timezone.utc)
    summary: dict[str, int] = {}

    with db_session() as db:
        for rule in cfg.get("rules", []):
            name = rule["name"]
            delta = _period_to_timedelta(rule.get("keep_for", ""))
            handler = _handler_for(rule)
            if delta is None or handler is None:
                summary[name] = 0
                continue
            cutoff = now - delta - grace
            n = _HANDLERS[handler](db, rule, cutoff, dry_run=dry_run)
            summary[name] = n
            if n:
                audit.record(
                    db,
                    action="retention.dry_run" if dry_run else "retention.delete",
                    detail=f"{name}: {n} record(s) past {cutoff.date()}"
                           + (" — dry run, nothing deleted" if dry_run else ""),
                )
    return summary


# --- per-rule delete routines ------------------------------------------------

def _expire_documents(db, rule: dict, cutoff: dt.datetime, *, dry_run: bool) -> int:
    applies = rule["applies_to"]
    q = (db.query(Document)
         .filter(Document.created_at < cutoff,
                 Document.doc_type.in_(applies["document_type"]),
                 Document.candidate_id.isnot(None)))
    outcome = applies.get("candidate_outcome")
    if outcome:
        q = q.join(Candidate, Document.candidate_id == Candidate.id).filter(
            Candidate.outcome == outcome
        )
    docs = q.all()
    if dry_run:
        return len(docs)

    n = 0
    for d in docs:
        try:
            delete_object(d.storage_key)
        except Exception as e:  # storage gone / unreachable — keep the row, retry next run
            audit.record(db, action="retention.error", entity_type="document",
                         entity_id=d.id, detail=f"storage delete failed: {e!r}")
            continue
        db.query(Extraction).filter(Extraction.document_id == d.id).delete(
            synchronize_session=False
        )
        db.delete(d)
        n += 1
    return n


def _expire_decision_records(db, rule: dict, cutoff: dt.datetime, *, dry_run: bool) -> int:
    applies = rule["applies_to"]
    types = set(applies.get("record_type", []))

    deferred = types & {"decision", "rubric_version"}
    if deferred and not dry_run:
        audit.record(db, action="retention.skip",
                     detail=f"{rule['name']}: {sorted(deferred)} are requisition-scoped — "
                            "not expired by the cron (needs requisition close-out)")

    aq = db.query(Assessment).filter(Assessment.created_at < cutoff)
    outcome = applies.get("candidate_outcome")
    if outcome:
        aq = aq.join(Candidate, Assessment.candidate_id == Candidate.id).filter(
            Candidate.outcome == outcome
        )
    assessment_ids = [a.id for a in aq.all()]
    if dry_run or not assessment_ids:
        return len(assessment_ids)

    # HumanReview -> Assessment (FK): reviews of an expiring assessment go with it.
    db.query(HumanReview).filter(HumanReview.assessment_id.in_(assessment_ids)).delete(
        synchronize_session=False
    )
    # Break the self-referential supersedes_id on any assessment we are keeping.
    db.query(Assessment).filter(Assessment.supersedes_id.in_(assessment_ids)).update(
        {Assessment.supersedes_id: None}, synchronize_session=False
    )
    db.query(Assessment).filter(Assessment.id.in_(assessment_ids)).delete(
        synchronize_session=False
    )
    return len(assessment_ids)


def _expire_audit_events(db, rule: dict, cutoff: dt.datetime, *, dry_run: bool) -> int:
    q = db.query(AuditEvent).filter(AuditEvent.created_at < cutoff)
    n = q.count()
    if not dry_run and n:
        q.delete(synchronize_session=False)
    return n


def _expire_ee_records(db, rule: dict, cutoff: dt.datetime, *, dry_run: bool) -> int:
    """Raw SQL against the segregated `ee` schema so `app.ee` stays out of this
    module's import graph. Retention is lifecycle, not scoring, but keeping the
    query raw removes any doubt about invariant 7."""
    count = db.execute(
        text("SELECT count(*) FROM ee.ee_records WHERE created_at < :c"), {"c": cutoff}
    ).scalar_one()
    if not dry_run and count:
        db.execute(
            text("UPDATE candidates SET ee_record_id = NULL WHERE ee_record_id IN "
                 "(SELECT id FROM ee.ee_records WHERE created_at < :c)"), {"c": cutoff}
        )
        db.execute(text("DELETE FROM ee.ee_records WHERE created_at < :c"), {"c": cutoff})
    return int(count)


_HANDLERS = {
    "documents": _expire_documents,
    "decision_records": _expire_decision_records,
    "audit_events": _expire_audit_events,
    "ee_records": _expire_ee_records,
}
