"""arq worker config.  Run:  arq workers.settings.WorkerSettings"""
from __future__ import annotations

from arq import cron
from arq.connections import RedisSettings

from app.config import settings
from workers.evaluate import evaluate_candidate
from workers.ingest import ingest_bundle, parse_job_spec
from workers.oad import parse_oad
from workers.retention import run_retention
from workers.transcribe import transcribe_interview


class WorkerSettings:
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    functions = [
        ingest_bundle,
        parse_job_spec,
        evaluate_candidate,
        transcribe_interview,
        parse_oad,
        run_retention,
    ]
    cron_jobs = [
        cron(run_retention, hour=2, minute=0),   # daily 02:00
    ]
    max_jobs = 4
    job_timeout = 600
