# Candidate Intelligence Platform — build shell

Starter scaffold for **Phase 0**. Companion to the design doc
(`../candidate-intelligence-platform.html`). Read that first; this file is the
"where does the code go" and "what do I stand up first" version.

Decision-support system: it ranks, explains and cites evidence. **A named person
makes every advance / reject / hire decision.** Nothing here should ever be able
to issue an outcome on its own.

---

## Stack

| Concern | Choice | Why |
|---|---|---|
| API + workers | **Python 3.12 + FastAPI** | document-and-LLM-heavy work; same `pymupdf` we used for the manual run; first-class Anthropic SDK |
| Job queue | **Redis + arq** | async, tiny, no broker sprawl |
| Database | **PostgreSQL 16** | one relational store; `alembic` migrations |
| Object storage | **MinIO** (S3 API) | on-prem now; swap the endpoint for Azure Blob later, no code change |
| OCR | **ocrmypdf** (Tesseract) on the box | adds a text layer to scanned PDFs; then `pymupdf` reads it |
| Transcription | **faster-whisper** + `pyannote.audio` diarisation, on the box | no audio leaves the host; test on real Interfile recordings before trusting |
| Web | **React + Vite** SPA | (HTMX + server templates is a fine Phase-0 shortcut if you want to move faster) |
| Auth | **custom RBAC**, argon2 password hashing, Redis-backed sessions | behind one interface so an OIDC provider replaces it later |

Everything runs as containers on **one Interfile-owned Linux host**. Host
firewalled to outbound-`api.anthropic.com`-only. Full-disk encryption. Nightly
encrypted backup of the Postgres + MinIO volumes.

---

## Repo layout

```
platform/
  docker-compose.yml          on-prem stack: api, worker, web, postgres, redis, minio
  docker-compose.dev.yml      dev overlay (source mounts, --reload, /data for samples) — not auto-loaded
  .env.example                copy to .env
  scripts/
    acceptance_dha.py         Phase 0 acceptance harness — ingest the real bundle, check vs the report
  api/
    app/
      main.py                 FastAPI entrypoint
      auth/                    RBAC — models, hashing, sessions, require_permission()
      requisitions/           the role: spec upload, status
      rubrics/                versioned; approve() is the hiring-manager checkpoint
      candidates/             one per person per requisition; identity resolution + manual-review queue
      documents/              cv | transcript_r1 | transcript_r2 | oad | reference
      extractions/            structured output + provenance (doc, page, span)
      assessments/            APPEND-ONLY. never an UPDATE. + the ranked shortlist
      reviews/                HumanReview — every override, with a reason
      decisions/              advance / reject / hire, decided_by, rationale
      audit/                  append-only AuditEvent for every model call + human action
      ee/                     SEGREGATED schema. EE-reporting role only. never joined to scoring.
      ee_reporting/           the only reader of ee/ — records + adverse-impact (4/5ths). scoring must not import it.
    migrations/
  workers/
    ingest.py                 split bundle -> OCR -> extract profile -> identity match
    evaluate.py               blind scoring against an approved rubric
    transcribe.py             audio -> diarised transcript
    oad.py                    parse OAD Survey PDF (see docs/oad-parsing.md)
    retention.py              scheduled deletion per config/retention.yml
  gateway/                    THE ONLY CODE THAT CALLS CLAUDE
    redaction.py              strip + tokenise names, SA ID nos, phones, emails, addresses
    prompts/                  versioned prompt templates — prompts/sift.v1.md etc.
    client.py                 Anthropic client, retries, cost + token metering
    schemas.py                pydantic models the responses MUST validate against
    cache.py                  cache on (prompt_version, redacted_input_hash)
  web/                        SPA — not built yet
  config/
    retention.example.yml
    rubric.dha-consultant.yml
  docs/
    privacy-notice.md
    oad-parsing.md
    rbac.md
  tests/
    test_import_boundaries.py  AST check — invariants 2 & 7, no deps needed
    test_redaction.py          invariant 3
    test_schemas.py            invariant 5
    test_scoring.py            band / weighted-score logic
    test_ingest.py             bundle split, text-quality, ToC/CV name divergence
```

---

## Non-negotiable invariants

1. **`assessments` is append-only.** A new view of a candidate is a new row that
   references the old one. No `UPDATE`. The sift verdict stays visible next to the
   holistic one.
2. **`gateway/` is the only package that imports the Anthropic SDK.** Everything
   else calls the gateway. This is what makes "only redacted text leaves the box"
   auditable.
3. **Redaction happens before the payload is built, not as a filter on the way
   out.** The model never receives a real name.
4. **One prompt version per requisition run.** Identical for every candidate.
   Prompt files are committed and referenced by version in every `assessment` row.
5. **Every score carries `evidence_refs`** pointing at document + page + span.
   A score with no citation is a bug, not a low-confidence result.
6. **Scoring cannot run until `rubric.status == 'approved'`** by a hiring manager.
7. **`ee.*` is never imported by scoring or ranking code.** Enforce with a lint
   rule / import boundary.

---

## Phase 0 — first steps, in order

1. `docker compose up` — Postgres, Redis, MinIO, empty API.
2. **Auth & RBAC** (`api/app/auth/`, spec in `docs/rbac.md`). Seed the five roles
   and one HR Admin user. `require_permission()` dependency.
3. **Requisition + document upload.** Store the DHA job spec and the CV bundle
   PDF in MinIO. Records in Postgres.
4. **Ingest worker.** ✅ done — `workers/ingest.py`. Splits the bundle by its
   embedded PDF outline (cross-checked against the text contents pages for the
   candidate IDs) → per-candidate PDFs → `ocrmypdf` the scanned ones → `pymupdf`
   text → ToC/CV name-divergence check → redact → gateway CV-profile extraction
   (`gateway/prompts/cv_profile.v1.md`). Unreadable / ambiguous / thin →
   `needs_confirmation`, never dropped. On the real DHA bundle: 68/68 split, all
   4 CVs the manual pass could not read recovered by OCR, 5 flagged for identity
   confirmation. See the acceptance harness below. The flagged candidates are
   worked through `GET .../candidates/queue` + `POST .../candidates/{id}/resolve`
   (confirm / duplicate / reject) before the sift runs.
5. **Rubric builder.** ✅ wired — `parse_job_spec` (`workers/ingest.py`) runs the
   job spec through `gateway/prompts/rubric.v1.md`, validates against
   `RubricDraft`, and writes a `status="draft"` Rubric; re-parsing forks a new
   version. Render it for the hiring manager; `approve()` freezes it and gates
   scoring (invariant 6). For the DHA pilot, `config/rubric.dha-consultant.yml`
   is the hand-authored equivalent (same schema) — load it directly.
6. **Gateway + redaction + sift prompt.** ✅ done — redaction, `sift.v1`,
   `SiftAssessment` validation, append-only `assessment` rows, band roll-up
   (`workers/evaluate.py`), and `_assemble_evidence` (structured extraction →
   citable prompt text, tagged with `document_id`). Runs end to end under
   `GATEWAY_DRY_RUN`; a live model key gives real scores.
7. **Assisted-sift review screen.** ✅ built — a server-rendered UI at **`/app`**
   (`api/app/web.py` + `templates/`, Jinja + vendored HTMX; the README's Phase-0
   shortcut, no build step). Login → requisitions → requisition detail (summary,
   document upload, rubric draft/edit/approve, the manual-review queue, the ranked
   shortlist with cited evidence inline, decision recording), plus a users-admin
   screen and the adverse-impact report. Every action delegates to the JSON
   handler, so UI and API cannot drift. The `/docs` Swagger UI is still there for
   the raw API. (A separate React `web/` service is no longer needed; the compose
   `web` stanza stays commented.)
8. **Acceptance harness** — `scripts/acceptance_dha.py` runs ingest over the real
   bundle and checks the breakdown against `../Screening_Report.md`:

   ```
   docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d
   docker compose -f docker-compose.yml -f docker-compose.dev.yml exec api alembic upgrade head
   docker compose -f docker-compose.yml -f docker-compose.dev.yml exec \
       -e PYTHONPATH=/app api python /app/scripts/acceptance_dha.py
   ```

   The full sift acceptance (ranked shortlist vs the 26 recommended) needs a
   live model key — the pipeline itself is wired end to end.

---

## Tests

```
pip install -r api/requirements-dev.txt
cd platform && pytest
```

`tests/` (see `tests/README.md`) covers the invariants above that can be checked
in isolation. **`tests/test_import_boundaries.py` needs no dependencies and no
database** — it is a static (AST) check that enforces invariants 2 and 7. Wire it
into CI as the first gate:

```
pytest tests/test_import_boundaries.py     # <1s, fails the build on a boundary breach
```

`tests/test_evidence.py` covers `_assemble_evidence` (structured extraction →
sift prompt text). The end-to-end sift acceptance (step 8, ranked shortlist vs
the 26 recommended) is Phase 1 — the pipeline is wired; it needs a live model key.

---

## Azure migration (later, not now)

Nothing in the core targets a cloud service. When the trigger is hit:
`MINIO_ENDPOINT` → Azure Blob (S3-compat shim or `azure-storage-blob`),
managed Postgres, container apps for api/worker/web, and — if you want — swap the
self-hosted OCR/whisper workers for Document Intelligence / AI Speech in the
**South Africa North** region. The queue boundary makes the workers drop-in.
