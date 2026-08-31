# API + workers

FastAPI app, arq workers, and the Claude gateway — one image, two entrypoints
(`uvicorn app.main:app` and `arq workers.settings.WorkerSettings`).

## Layout note

The design doc shows each domain as a package (`auth/`, `requisitions/`, …).
For Phase 0 each domain is a **single module** under `app/` (`auth.py`,
`requisitions.py`, …) — same boundaries, fewer files. Explode a module into a
package the moment it grows past ~200 lines.

```
app/
  config.py        settings from env
  db.py            engine, Session, Base
  deps.py          get_db, get_principal, require(permission)
  rbac.py          permission string constants + role -> permission seed data
  audit.py         AuditEvent model + record()
  auth.py          User/Role/Permission models, argon2, Redis sessions, /auth routes
  auth_seed.py     seed roles, permissions, first HR Admin
  requisitions.py  Requisition, JobSpecDocument + routes
  rubrics.py       Rubric (versioned) + edit/approve routes   <- approve() is the human checkpoint
  candidates.py    Candidate + routes; the manual-review queue (.../candidates/queue, .../resolve)
  documents.py     Document, S3 storage wrapper, upload route
  extractions.py   Extraction model (structured output + provenance)
  assessments.py   Assessment (APPEND-ONLY), HumanReview + routes; the ranked .../shortlist
  decisions.py     Decision + routes
  ee.py            EERecord — segregated. DO NOT import from scoring code.
  ee_reporting.py  the ONLY reader of the ee store: /ee/records + .../adverse-impact (4/5ths). May import ee; scoring code may not import this.
  users.py         user & role admin (user.manage): create / patch / password reset
  pipeline.py      POST .../pipeline/sift  -> enqueue arq job
  web.py           server-rendered UI at /app (Jinja); actions delegate to the JSON handlers
  templates/       *.html for web.py           static/  app.css + vendored htmx.min.js
  main.py          wires the routers + mounts /static
  scripts_init_db.py   Base.metadata.create_all for a quick Phase-0 start
```

## Run

```
cp .env.example .env            # from platform/ ; fill in secrets
cp config/retention.example.yml config/retention.yml
docker compose up --build
docker compose exec api alembic upgrade head               # create tables (public + ee schemas)
docker compose exec api python -m app.auth_seed            # roles + first admin
open http://127.0.0.1:8000/docs
```

`migrations/versions/` has the initial migration; `alembic upgrade head` is the
real path (it creates the `ee` schema too). `python -m app.scripts_init_db`
(`Base.metadata.create_all`) is an equivalent quick path for a throwaway DB.
After a model change: `alembic revision --autogenerate -m "…"`, eyeball the file
(circular / `use_alter` FKs and the `ee` schema need a hand), `alembic upgrade head`.
`alembic check` fails if the models and migrations have drifted — wire it into CI.

## Tests

```
pip install -r api/requirements-dev.txt
cd platform && pytest
```

See `platform/tests/README.md`. `tests/test_import_boundaries.py` enforces
invariants 2 and 7 statically (no deps, no DB) — run it in CI before install.

## Dev overlay + acceptance harness

```
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d
```

mounts `app/ gateway/ workers/ scripts/` for live edits, runs the API with
`--reload`, and mounts the repo root at `/data` so `scripts/acceptance_dha.py`
can read the sample DHA PDFs. That script ingests the real 68-candidate bundle
and checks the result against `../Screening_Report.md`.

## Invariants (from platform/README.md — do not break)

1. `assessments` is append-only. No `UPDATE`.
2. Only `gateway/` imports the `anthropic` SDK.
3. Redaction happens before the payload is built.
4. One prompt version per requisition run, recorded on every assessment row.
5. Every score carries `evidence_refs`.
6. Scoring is blocked until `rubric.status == 'approved'`.
7. `app.ee` is never imported by scoring / ranking code.
