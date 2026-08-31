"""Server-rendered UI (Jinja templates + a little HTMX).

Phase-0 shortcut per platform/README — no SPA, no build step. Every screen is
HTML rendered here; the actions delegate straight to the JSON route handlers
(called as plain functions with an explicit db + principal), so the UI and the
API cannot drift.

Auth is the same Redis session cookie the API uses. Mounted at /app; `/` bounces
here.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import candidates as candidates_mod
from app import decisions as decisions_mod
from app import documents as documents_mod
from app import ee_reporting, pipeline
from app import rubrics as rubrics_mod
from app import users as users_mod
from app.assessments import requisition_summary, shortlist
from app.auth import (Principal, User, authenticator, create_session, destroy_session,
                      verify_password)
from app.candidates import Candidate
from app.config import settings
from app.deps import get_db
from app.rbac import (ADVERSE_IMPACT_RUN, DECISION_RECORD, DOCUMENT_UPLOAD, MANUAL_QUEUE_RESOLVE,
                      PIPELINE_RUN, REQUISITION_CREATE, ROLE_DESCRIPTIONS, ROLE_PERMISSIONS,
                      RUBRIC_APPROVE, RUBRIC_EDIT, USER_MANAGE)
from app.requisitions import (Requisition, RequisitionIn, _visible, create_requisition,
                              load_requisition)
from app.rubrics import RubricContentIn, _current

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.filters["pretty_json"] = lambda v: json.dumps(v, indent=2, sort_keys=True)

router = APIRouter(tags=["web"], include_in_schema=False)


# --- auth / helpers ----------------------------------------------------

class _Redirect(HTTPException):
    def __init__(self, to: str):
        super().__init__(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": to})


def principal(request: Request, db: Session = Depends(get_db)) -> Principal:
    p = authenticator.authenticate(request, db)
    if not p:
        raise _Redirect("/app/login")
    return p


def _need(p: Principal, perm: str) -> None:
    if not p.has(perm):
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"You need the '{perm}' permission for that.")


def _ctx(request: Request, p: Principal, **extra) -> dict:
    return {"request": request, "me": p, "error": request.query_params.get("error"),
            "msg": request.query_params.get("msg"), **extra}


def _back(to: str, *, error: str | None = None, msg: str | None = None) -> RedirectResponse:
    if error:
        to += f"?error={quote(str(error))}"
    elif msg:
        to += f"?msg={quote(msg)}"
    return RedirectResponse(to, status.HTTP_303_SEE_OTHER)


def _do(action, back: str, ok: str) -> RedirectResponse:
    try:
        action()
    except HTTPException as e:
        return _back(back, error=e.detail)
    return _back(back, msg=ok)


async def _do_async(coro, back: str, ok: str) -> RedirectResponse:
    try:
        await coro
    except HTTPException as e:
        return _back(back, error=e.detail)
    return _back(back, msg=ok)


# --- auth screens ----------------------------------------------------

@router.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/app/requisitions", status.HTTP_303_SEE_OTHER)


@router.get("/app", include_in_schema=False)
def app_root():
    return RedirectResponse("/app/requisitions", status.HTTP_303_SEE_OTHER)


@router.get("/app/login", response_class=HTMLResponse)
def login_form(request: Request):
    return templates.TemplateResponse("login.html", {"request": request,
                                                     "error": request.query_params.get("error")})


@router.post("/app/login")
def login_submit(request: Request, email: str = Form(...), password: str = Form(...),
                 db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == email))
    if not user or user.status != "active" or not verify_password(user.password_hash, password):
        return templates.TemplateResponse(
            "login.html", {"request": request, "error": "Invalid email or password."},
            status_code=status.HTTP_401_UNAUTHORIZED)
    resp = RedirectResponse("/app/requisitions", status.HTTP_303_SEE_OTHER)
    resp.set_cookie(settings.session_cookie, create_session(user.id), httponly=True,
                    samesite="lax", max_age=settings.session_ttl_seconds, path="/")
    return resp


@router.post("/app/logout")
def logout(request: Request):
    sid = request.cookies.get(settings.session_cookie)
    if sid:
        destroy_session(sid)
    resp = RedirectResponse("/app/login", status.HTTP_303_SEE_OTHER)
    resp.delete_cookie(settings.session_cookie, path="/")
    return resp


# --- requisitions --------------------------------------------------

@router.get("/app/requisitions", response_class=HTMLResponse)
def requisitions_list(request: Request, db: Session = Depends(get_db),
                      p: Principal = Depends(principal)):
    reqs = list(db.scalars(_visible(p).order_by(Requisition.created_at.desc())))
    return templates.TemplateResponse("requisitions.html", _ctx(
        request, p, reqs=reqs, can_create=p.has(REQUISITION_CREATE)))


@router.post("/app/requisitions")
def requisitions_create(reference: str = Form(...), title: str = Form(...),
                        db: Session = Depends(get_db), p: Principal = Depends(principal)):
    _need(p, REQUISITION_CREATE)
    try:
        req = create_requisition(RequisitionIn(reference=reference, title=title), db=db, principal=p)
    except HTTPException as e:
        return _back("/app/requisitions", error=e.detail)
    return _back(f"/app/requisitions/{req.id}", msg="Requisition created.")


@router.get("/app/requisitions/{req_id}", response_class=HTMLResponse)
def requisition_detail(req_id: uuid.UUID, request: Request, db: Session = Depends(get_db),
                       p: Principal = Depends(principal)):
    req = load_requisition(req_id, db, p)
    rubric = _current(db, req_id)
    summary = requisition_summary(req_id, db=db, principal=p)
    queue = candidates_mod.manual_queue(req_id, db=db, principal=p)
    rows = shortlist(req_id, db=db, principal=p)
    docs = list(db.scalars(select(documents_mod.Document).where(
        documents_mod.Document.requisition_id == req_id)))
    decs = list(db.scalars(select(decisions_mod.Decision).where(
        decisions_mod.Decision.requisition_id == req_id
    ).order_by(decisions_mod.Decision.created_at.desc())))
    cands = list(db.scalars(select(Candidate).where(Candidate.requisition_id == req_id)))
    return templates.TemplateResponse("requisition_detail.html", _ctx(
        request, p, req=req, rubric=rubric, summary=summary, queue=queue, rows=rows,
        docs=docs, decs=decs, cand_names={str(c.id): c.display_name for c in cands},
        resolved_cands=[c for c in cands if c.identity_status == "resolved"],
        can_edit_rubric=p.has(RUBRIC_EDIT),
        can_approve=p.has(RUBRIC_APPROVE) and req.hiring_manager_id == p.user_id,
        can_upload=p.has(DOCUMENT_UPLOAD), can_run=p.has(PIPELINE_RUN),
        can_resolve=p.has(MANUAL_QUEUE_RESOLVE), can_decide=p.has(DECISION_RECORD),
        can_ee=p.has(ADVERSE_IMPACT_RUN)))


@router.post("/app/requisitions/{req_id}/job-spec")
async def web_upload_job_spec(req_id: uuid.UUID, file: UploadFile,
                              db: Session = Depends(get_db), p: Principal = Depends(principal)):
    _need(p, DOCUMENT_UPLOAD)
    back = f"/app/requisitions/{req_id}"
    return await _do_async(documents_mod.upload_job_spec(req_id, file=file, db=db, principal=p),
                           back, "Job spec uploaded.")


@router.post("/app/requisitions/{req_id}/cv-bundle")
async def web_upload_bundle(req_id: uuid.UUID, file: UploadFile,
                            db: Session = Depends(get_db), p: Principal = Depends(principal)):
    _need(p, DOCUMENT_UPLOAD)
    back = f"/app/requisitions/{req_id}"
    return await _do_async(documents_mod.upload_cv_bundle(req_id, file=file, db=db, principal=p),
                           back, "CV bundle uploaded — ingest is running.")


@router.post("/app/requisitions/{req_id}/rubric/parse")
async def web_rubric_parse(req_id: uuid.UUID, db: Session = Depends(get_db),
                           p: Principal = Depends(principal)):
    _need(p, RUBRIC_EDIT)
    return await _do_async(pipeline.parse_job_spec(req_id, db=db, principal=p),
                           f"/app/requisitions/{req_id}", "Rubric draft requested.")


@router.post("/app/requisitions/{req_id}/rubric/edit")
def web_rubric_edit(req_id: uuid.UUID, content: str = Form(...), db: Session = Depends(get_db),
                    p: Principal = Depends(principal)):
    _need(p, RUBRIC_EDIT)
    back = f"/app/requisitions/{req_id}"
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as e:
        return _back(back, error=f"Rubric is not valid JSON: {e}")
    return _do(lambda: rubrics_mod.edit_rubric(req_id, RubricContentIn(content=parsed),
                                               db=db, principal=p), back, "Rubric saved.")


@router.post("/app/requisitions/{req_id}/rubric/approve")
def web_rubric_approve(req_id: uuid.UUID, db: Session = Depends(get_db),
                       p: Principal = Depends(principal)):
    _need(p, RUBRIC_APPROVE)
    return _do(lambda: rubrics_mod.approve_rubric(req_id, db=db, principal=p),
               f"/app/requisitions/{req_id}", "Rubric approved — scoring is unlocked.")


@router.post("/app/requisitions/{req_id}/sift")
async def web_run_sift(req_id: uuid.UUID, db: Session = Depends(get_db),
                       p: Principal = Depends(principal)):
    _need(p, PIPELINE_RUN)
    return await _do_async(pipeline.run_sift(req_id, db=db, principal=p),
                           f"/app/requisitions/{req_id}",
                           "Sift enqueued for the resolved candidates.")


@router.post("/app/requisitions/{req_id}/candidates/{cand_id}/resolve")
def web_resolve(req_id: uuid.UUID, cand_id: uuid.UUID, action: str = Form(...),
                reason: str = Form(...), display_name: str = Form(""),
                merged_into_id: str = Form(""), db: Session = Depends(get_db),
                p: Principal = Depends(principal)):
    _need(p, MANUAL_QUEUE_RESOLVE)
    back = f"/app/requisitions/{req_id}"
    try:
        body = candidates_mod.ResolveIn(
            action=action, reason=reason, display_name=display_name or None,
            merged_into_id=uuid.UUID(merged_into_id) if merged_into_id else None)
    except (ValueError, TypeError) as e:
        return _back(back, error=str(e))
    return _do(lambda: candidates_mod.resolve_candidate(req_id, cand_id, body, db=db, principal=p),
               back, f"Candidate {action}.")


@router.post("/app/requisitions/{req_id}/decisions")
async def web_decision(req_id: uuid.UUID, request: Request, db: Session = Depends(get_db),
                       p: Principal = Depends(principal)):
    _need(p, DECISION_RECORD)
    back = f"/app/requisitions/{req_id}"
    form = await request.form()
    try:
        body = decisions_mod.DecisionIn(
            stage=form.get("stage", "sift"),
            advanced=[uuid.UUID(x) for x in form.getlist("advanced")],
            rejected=[uuid.UUID(x) for x in form.getlist("rejected")],
            rationale=form.get("rationale", ""))
    except (ValueError, TypeError) as e:
        return _back(back, error=str(e))
    return _do(lambda: decisions_mod.record_decision(req_id, body, db=db, principal=p),
               back, "Decision recorded.")


@router.get("/app/requisitions/{req_id}/adverse-impact", response_class=HTMLResponse)
def web_adverse_impact(req_id: uuid.UUID, request: Request, db: Session = Depends(get_db),
                       p: Principal = Depends(principal)):
    _need(p, ADVERSE_IMPACT_RUN)
    req = load_requisition(req_id, db, p)
    report = ee_reporting.adverse_impact(req_id, db=db, principal=p)
    return templates.TemplateResponse("adverse_impact.html", _ctx(request, p, req=req, report=report))


# --- users ---------------------------------------------------------

@router.get("/app/users", response_class=HTMLResponse)
def web_users(request: Request, db: Session = Depends(get_db), p: Principal = Depends(principal)):
    _need(p, USER_MANAGE)
    return templates.TemplateResponse("users.html", _ctx(
        request, p, users=users_mod.list_users(db=db, principal=p),
        roles=sorted(ROLE_PERMISSIONS), role_help=ROLE_DESCRIPTIONS))


@router.post("/app/users")
async def web_user_create(request: Request, email: str = Form(...), display_name: str = Form(...),
                          password: str = Form(...), db: Session = Depends(get_db),
                          p: Principal = Depends(principal)):
    _need(p, USER_MANAGE)
    roles = (await request.form()).getlist("roles")
    return _do(lambda: users_mod.create_user(
        users_mod.UserCreate(email=email, display_name=display_name, password=password, roles=roles),
        db=db, principal=p), "/app/users", f"Created {email}.")


@router.post("/app/users/{user_id}")
async def web_user_update(user_id: uuid.UUID, request: Request, db: Session = Depends(get_db),
                          p: Principal = Depends(principal)):
    _need(p, USER_MANAGE)
    form = await request.form()
    body = users_mod.UserUpdate(status=form.get("status") or None,
                                roles=form.getlist("roles") or None)
    return _do(lambda: users_mod.update_user(user_id, body, db=db, principal=p),
               "/app/users", "User updated.")
