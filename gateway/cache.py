"""Response cache keyed on (prompt_version, redacted_input_hash).

Re-running a sift after a rubric tweak that doesn't change a given candidate's
prompt is then free. Keyed on the REDACTED input, so no PII in cache keys.
"""
from __future__ import annotations

import hashlib
import json

import redis

from app.config import settings

_r = redis.Redis.from_url(settings.redis_url, decode_responses=True)
_TTL = 60 * 60 * 24 * 30


def _key(prompt_version: str, redacted_input: str) -> str:
    h = hashlib.sha256(f"{prompt_version}\x00{redacted_input}".encode()).hexdigest()
    return f"gwcache:{h}"


def get(prompt_version: str, redacted_input: str) -> dict | None:
    raw = _r.get(_key(prompt_version, redacted_input))
    return json.loads(raw) if raw else None


def put(prompt_version: str, redacted_input: str, value: dict) -> None:
    _r.setex(_key(prompt_version, redacted_input), _TTL, json.dumps(value))
