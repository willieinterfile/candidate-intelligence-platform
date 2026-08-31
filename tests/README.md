# tests/

Phase 0 tests. Two tiers:

| File | Needs | Enforces |
|---|---|---|
| `test_import_boundaries.py` | **nothing** (stdlib `ast`) | invariant 2 (only `gateway/` imports `anthropic`), invariant 7 (`app.ee` / `app.ee_reporting` never reach scoring/ranking/gateway code) |
| `test_redaction.py` | `pydantic` | invariant 3 — names + SA ID / phone / email / URL are gone before anything leaves; `assert_clean` backstop; `rehydrate` round-trips |
| `test_schemas.py` | `pydantic` (one test also `pyyaml` / `sqlalchemy`) | invariant 5 — response shapes, score bounds, `has_citations()`; `RubricDraft` validation + the pilot `rubric.dha-consultant.yml` conforms to it |
| `test_scoring.py` | `pydantic` + `sqlalchemy` + `psycopg` | `_score_and_band` weighted roll-up and band thresholds |
| `test_evidence.py` | `pydantic` + `sqlalchemy` | `_assemble_evidence` — cv_profile Extraction → citable sift prompt text (document_id tag, provenance spans, graceful gaps) |
| `test_retention.py` | `sqlalchemy` + `pyyaml` | `_period_to_timedelta` and `_handler_for` — which rules in the shipped `retention.yml` the cron acts on, and that no time-bounded delete rule lacks a routine |
| `test_ingest.py` | above + `pymupdf` | bundle split from the PDF outline, text-quality scoring, ToC/CV name-divergence detection (OCR path runs in the container, not here) |
| `test_routes_auth.py` | `fastapi` + `sqlalchemy` | the RBAC matrix over every protected route: 401 with no principal, 403 without the permission, past-the-guard with it (fake DB session) |
| `test_worker_wiring.py` | `sqlalchemy` + `arq` | `workers.settings` registers every model so `configure_mappers()` resolves `candidates.ee_record_id` → `ee.ee_records` |

## Run

```
cd platform
pip install -r api/requirements-dev.txt
pytest
```

`test_import_boundaries.py` is the one to wire into CI first — it runs in <1s
with no install step and fails the build if someone gives scoring code a path to
the EE data or imports the Anthropic SDK outside the gateway:

```
pytest tests/test_import_boundaries.py
```

## Integration tests (`tests/integration/`)

Real Postgres, real SQLAlchemy, real FastAPI routing. **Skipped** unless
`CIP_TEST_DATABASE_URL` is set, so the default `pytest` run stays offline.

```
docker run -d --name cip-pg -e POSTGRES_DB=cip -e POSTGRES_USER=cip \
    -e POSTGRES_PASSWORD=cip -p 5433:5432 postgres:16

DATABASE_URL=postgresql+psycopg://cip:cip@localhost:5433/cip \
CIP_TEST_DATABASE_URL=1 GATEWAY_DRY_RUN=true pytest tests/integration
```

`DATABASE_URL` must be exported **before** pytest starts (`app.config` reads the
environment once, at import). The session fixture **drops and recreates the whole
database** from the ORM metadata — point it at a throwaway DB, not one you care
about. The Alembic migration is checked separately with `alembic check`.

| File | Covers |
|---|---|
| `test_manual_queue.py` | `.../candidates/queue` + `/resolve` — confirm / duplicate / reject, the 400/409 guards, the audit trail |
| `test_shortlist.py` | ranking (band then score), latest-assessment-wins, the `shortlist_review` status transition, exclusions |
| `test_adverse_impact.py` | the four-fifths maths, small/undeclared-group exclusion, `/ee/records` filter + `ee.read` gate |
| `test_retention_delete.py` | `_expire_documents` / `_expire_decision_records` / `_expire_audit_events` / `_expire_ee_records` — dry-run counts, storage-object purge, FK-ordered deletes |
| `test_evaluate_worker.py` | `evaluate_candidate` — assessment + audit row, the supersede chain, unapproved-rubric refusal, the unknown-document citation flag |
| `test_backend_gaps.py` | user management (create/list/patch/reset, self-disable guard), document download, decision status transitions (`in_interviews` / `closed` / `hired`), requisition summary counts |

## Acceptance harness (not a pytest)

`../scripts/acceptance_dha.py` ingests the real DHA bundle in the container and
checks the candidate breakdown against `../../Screening_Report.md` (68 split,
4 OCR-recovered, 5 flagged). See `platform/README.md` step 8.

## Not covered yet (Phase 1)

- Sift acceptance: ranked shortlist vs the 26 recommended candidates (the
  pipeline is wired end to end; needs a live model key).
- `workers/ingest` (`ingest_bundle`, `parse_job_spec`) as a whole — needs object
  storage (MinIO) as well as a DB; the acceptance harness exercises `ingest_bundle`.
- Object-level "own requisition" scoping across every router (integration tests
  cover the routes they touch; the rest lean on `test_routes_auth.py` + the
  shared `load_requisition` helper).
- `_text_or_ocr` OCR branch (needs `ocrmypdf` — covered by the acceptance harness).
