from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

# Import every module that defines models so they register on Base.metadata
# before create_all / autogenerate runs.
from app import (  # noqa: F401
    audit, auth, requisitions, rubrics, candidates,
    documents, extractions, assessments, decisions, ee, ee_reporting, pipeline, users, web,
)

app = FastAPI(
    title="Candidate Intelligence Platform — API",
    version="0.1.0",
    description="Decision-support recruitment screening. The system ranks and "
                "evidences; a named person makes every advance / reject / hire decision.",
)

app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")


@app.get("/health", tags=["meta"])
def health():
    return {"status": "ok"}


app.include_router(auth.router)
app.include_router(users.router)
app.include_router(requisitions.router)
app.include_router(rubrics.router)
app.include_router(candidates.router)
app.include_router(documents.router)
app.include_router(assessments.router)
app.include_router(decisions.router)
app.include_router(ee_reporting.router)
app.include_router(pipeline.router)
app.include_router(web.router)
