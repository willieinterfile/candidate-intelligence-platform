# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Candidate Intelligence Platform (`cip`) — decision-support recruitment screening. It ranks,
explains, and cites evidence for candidates against an approved rubric. **A named person makes
every advance / reject / hire decision**; no code path may issue an outcome on its own. Currently
**Phase 0** (scaffold): the auth / requisition / rubric-draft / ingest / sift spine is wired end to end
(runs under `GATEWAY_DRY_RUN`), the retention worker runs (in `dry_run` mode by
default), and there is a **server-rendered UI** at `/app` (`app/web.py` +
`app/templates/`); the transcription and OAD workers are documented stubs (see
"Known stubs" below). The pilot dataset is the DHA Technical Call
Centre Agent requisition (R0044794, 68-candidate CV bundle).

The design doc is `../candidate-intelligence-platform.html`; `../Screening_Report.md` is the
reference output for the pilot. This repo is not a git repository.

## Commands

Run everything from `platform/`.

```bash
# Stack (Postgres, Redis, MinIO, api, worker)
cp .env.example .env                              # fill in secrets; ANTHROPIC_API_KEY, *_PASSWORD, SESSION_SECRET
cp config/retention.example.yml config/retention.yml
docker compose up --build
docker compose exec api alembic upgrade head            # create tables (public + ee schemas)
docker compose exec api python -m app.auth_seed         # seed 5 roles + first HR Admin
# UI: http://127.0.0.1:8000/app   ·   API docs: http://127.0.0.1:8000/docs

# Dev overlay: source mounts, --reload, repo root mounted read-only at /data
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build

# Unit tests (no running stack; integration tests self-skip)
pip install -r api/requirements-dev.txt
pytest                                            # all
pytest tests/test_import_boundaries.py            # the CI gate — <1s, no deps, no DB
pytest tests/test_scoring.py::test_mid_score_is_borderline   # single test

# Integration tests — real Postgres, real routing (self-skip without CIP_TEST_DATABASE_URL)
docker run -d --name cip-pg -e POSTGRES_DB=cip -e POSTGRES_USER=cip \
    -e POSTGRES_PASSWORD=cip -p 5433:5432 postgres:16
DATABASE_URL=postgresql+psycopg://cip:cip@localhost:5433/cip \
CIP_TEST_DATABASE_URL=1 GATEWAY_DRY_RUN=true pytest tests/integration

# Acceptance harness (Phase 0, step 8) — ingest the real DHA bundle, check vs the report
docker compose -f docker-compose.yml -f docker-compose.dev.yml exec api alembic upgrade head
docker compose -f docker-compose.yml -f docker-compose.dev.yml exec -e PYTHONPATH=/app api \
    python /app/scripts/acceptance_dha.py

# Migrations — migrations/versions/ has the initial; alembic check fails on model/migration drift
docker compose exec api alembic revision --autogenerate -m "..."   # then hand-fix ee schema + use_alter FKs
docker compose exec api alembic upgrade head

# Lint
ruff check .
```

`GATEWAY_DRY_RUN=true` (default in the dev overlay) runs the whole pipeline but the gateway returns
a canned schema-valid response — no Claude call, no spend. Set it false for a real run.

## Architecture

**One Docker image, two entrypoints** (`api/Dockerfile`): `uvicorn app.main:app` and
`arq workers.settings.WorkerSettings`. Three importable roots ship side by side at `/app`:

| Package | Path | Role |
|---|---|---|
| `app` | `api/app/` | FastAPI app: models, routers, RBAC, audit |
| `gateway` | `gateway/` | **the only package that calls Claude** |
| `workers` | `workers/` | arq background jobs (ingest, evaluate, transcribe, oad, retention) |

`pytest.ini` sets `pythonpath = . api` so tests import `app.*`, `gateway.*`, `workers.*` the same
way the image lays them out.

**Domain modules, not packages.** Each domain in `app/` is a single module (`auth.py`,
`requisitions.py`, …) — same boundaries as the design doc's package layout, fewer files. Explode a
module into a package once it passes ~200 lines. Model classes live next to their routers; every
model module must be imported at each process entry point so `Base.metadata` is complete — see
**Model registration** below.

**Request flow.** `deps.get_db` (SQLAlchemy `Session`, no autoflush) + `deps.get_principal`
(session cookie → Redis → `User` → `Principal`) + `deps.require("permission")` route guard.
Permission strings and the role→permission map are in `app/rbac.py` (mirrors `docs/rbac.md`).
Object-level scoping ("own requisition only" for hiring managers) is enforced in each router's query
via `requisitions.load_requisition` / `_visible`, **not** in `require()`.

**Pipeline.** upload job spec → `POST .../rubric/parse` (enqueues `parse_job_spec`) → hiring manager
edits via `PUT .../rubric` → `POST .../rubric/approve` (the human checkpoint; freezes rubric, only
the requisition's own hiring_manager) → upload CV bundle (auto-enqueues `ingest_bundle`) → clear the
manual-review queue (`GET .../candidates/queue`, `POST .../candidates/{id}/resolve` with
confirm / duplicate / reject) → `POST .../pipeline/sift` (enqueues `evaluate_candidate` per resolved
candidate) → assessments → `GET .../shortlist` (ranked best-band-first, evidence inline; auto-advances
`req.status` to `shortlist_review` once all resolved candidates are scored) → hiring manager confirms
→ `POST .../decisions` (advances `req.status` to `in_interviews`; a `hire`/`final`-stage decision
closes it and marks the advanced candidates `hired`). `pipeline.enqueue` lazily creates the arq
Redis pool.

**Model registration.** Every model module must be imported at each process entry point so
SQLAlchemy can resolve cross-table FKs (notably `candidates.ee_record_id` → `ee.ee_records`, which
`workers/ingest.py` may not import itself — invariant 7). Those entry points: `app/main.py`,
`app/scripts_init_db.py`, `api/migrations/env.py`, **`workers/settings.py`** (the arq bootstrap),
and `scripts/acceptance_dha.py`. `tests/test_worker_wiring.py` guards the worker case.

**Ingest** (`workers/ingest.py`, implemented against the real DHA bundle): split the bundle by its
embedded PDF outline (cross-checked positionally against the parsed text "Table of Contents" for
candidate IDs) → `ocrmypdf --force-ocr` for scanned CVs, keeping whichever of embedded/OCR text
scores higher on a word-shape heuristic (`_text_quality_score`) → ToC-vs-CV-body name-divergence
check (conservative Levenshtein match; a miss only routes to manual review, never drops a candidate)
→ redact → gateway `cv_profile.v1` extraction → `Extraction` row. Unreadable / ambiguous / thin
profiles get `identity_status != "resolved"` and stay in the manual queue.

**Gateway** (`gateway/`). `GatewayClient.complete_json(prompt_name=, schema=, redacted_content=,
variables=)`:
- `assert_clean()` the content (backstop only — callers redact first), load the versioned prompt
  from `gateway/prompts/<name>.md`, check the Redis cache (`gateway/cache.py`, keyed on
  `sha256(prompt_version + redacted_input)` — no PII in keys), else call the model with retries,
  parse + validate against the pydantic `schema` (`gateway/schemas.py`) or raise
  `GatewayResponseError`, meter tokens/cost, return a `GatewayResult`.
- The `anthropic` import is **lazy, inside `_call`**, so importing the gateway doesn't require the
  SDK. `test_import_boundaries.py` enforces this.
- Prompts are versioned by filename (`sift.v1`, `cv_profile.v1`, `rubric.v1`, `oad_chart.v1`). The
  version is stored on every `assessment` row.

**Scoring** (`workers/evaluate.py`). Redact candidate evidence → gateway `sift.v1` →
`SiftAssessment` → `_score_and_band` (mandatory `fail` ⇒ `do_not_advance`, no score; mandatory
`uncertain` ⇒ cap at `borderline`; else rubric-weighted mean of 1-5 criterion scores → band at
3.5 / 2.8 thresholds). New `Assessment` row points `supersedes_id` at the previous one for the same
stage — never an UPDATE. An `audit.record(action="gateway.call", ...)` follows every call (token
counts + prompt version, no content).

**Storage.** `documents.py` wraps the S3 API (`boto3`) against MinIO now; `S3_ENDPOINT` swaps to
Azure Blob later with no code change. `put_object` / `get_object` / `delete_object` by key.

**UI** (`app/web.py`, mounted at `/app`; `app/templates/` Jinja + vendored
`app/static/htmx.min.js`). Server-rendered, no build step — the README's blessed
Phase-0 shortcut. Same Redis session cookie as the API. Each action **delegates
to the JSON route handler** (called as a plain function with an explicit `db` +
`principal`, bypassing its `Depends(require(...))`, so `web.py` re-checks the
permission with `_need`) — the UI and API can't drift. Screens: login,
requisitions list/create, requisition detail (summary header, documents +
upload, rubric draft/edit/approve, manual-review queue, ranked shortlist with
inline evidence, decision recording), users admin, adverse-impact.

**Retention** (`workers/retention.py`, daily 02:00 cron). Reads
`config/retention.yml`; for each rule with a numeric `keep_for` and `then: delete`
it purges rows past `period + deletion_grace_days`. `dry_run: true` in that file
(the default, even if absent) logs what would go without deleting — flip it only
after legal/HR sign-off. Covers unsuccessful-candidate documents (+ their
extractions + storage objects), unsuccessful-candidate assessments/reviews, the
audit log (7y) and `ee.ee_records` (5y, via raw SQL to keep `app.ee` out of the
import graph). `decision`/`rubric_version` expiry, legal holds, and POPIA s24
early-deletion requests need model/flow support that doesn't exist yet.

**EE data is segregated** (`app/ee.py`): its own Postgres `ee` schema, one-directional link
(`candidates.ee_record_id` → `ee.ee_records`, no FK back). `app/ee_reporting.py` is the **only**
module that reads it — `GET /ee/records` (`ee_reporting` role; not requisition-scoped, filters by
the `requisition_ref` string) and `GET .../adverse-impact` (`hr_admin`; four-fifths selection-rate
check at the sift stage, advisory). `ee_reporting` may import `app.ee`; anything that scores or
ranks may import neither — `test_import_boundaries.py` enforces both directions.

## Non-negotiable invariants

These are enforced (tests, code) and must not be broken:

1. **`assessments` is append-only.** A new view is a new row referencing the one it supersedes. No `UPDATE`.
2. **Only `gateway/` imports the `anthropic` SDK**, and it imports it lazily inside the call method.
3. **Redaction happens before the payload is built** (in the caller), not as an output filter. The model never receives a real name.
4. **One prompt version per requisition run**, identical for every candidate, recorded on every `assessment` row.
5. **Every score carries `evidence_refs`** (document + page + span). A score with no citation is a bug.
6. **Scoring cannot run until `rubric.status == 'approved'`** by the requisition's hiring manager.
7. **`app.ee` is never imported by scoring / ranking / gateway code.**

`tests/test_import_boundaries.py` statically enforces 2 and 7 (pure `ast`, no deps) — wire it as the
first CI gate. The forbidden-import list is `EE_FORBIDDEN` in that file; update it when you add a
module that scores, ranks, or feeds the model.

## Known stubs (raise `NotImplementedError` or documented placeholders)

- `workers/transcribe._transcribe` — faster-whisper + pyannote diarisation (Phase 2).
- `workers/oad.py` — `_bullets_between`, `_paragraphs_between`, `_trait_scores_from_chart_image` (Phase 3; see `docs/oad-parsing.md`).

## Conventions

- All models use `UUIDPKMixin` + `TimestampMixin` from `app/db.py`; explicit constraint
  `NAMING` convention there keeps Alembic autogenerate stable.
- Python 3.12, `from __future__ import annotations` at the top of every module.
- Pin dependency versions in `api/requirements.txt` before relying on them (currently `.*` ranges).
- The model id is pinned via `CIP_MODEL` (`claude-sonnet-5`); bump deliberately and it will be
  recorded on assessments.
