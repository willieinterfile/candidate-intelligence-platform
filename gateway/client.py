"""The one door to Claude.

Responsibilities:
  - load a versioned prompt template
  - (caller has already redacted the content — we assert it, we don't trust it)
  - call the model, retry on transient errors
  - validate the JSON response against a pydantic schema
  - cache on (prompt_version, redacted_input_hash)
  - meter tokens + cost, and hand back enough for the caller to write an audit row
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Type, TypeVar

from pydantic import BaseModel, ValidationError

from app.config import settings
from gateway import cache
from gateway.redaction import assert_clean

_PROMPTS = Path(__file__).parent / "prompts"
T = TypeVar("T", bound=BaseModel)

# USD per 1M tokens — update when pricing changes. Illustrative only.
_PRICE = {"claude-sonnet-5": (3.0, 15.0)}


@dataclass
class GatewayResult:
    parsed: BaseModel
    raw_text: str
    prompt_version: str
    model_id: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    cached: bool
    dry_run: bool = False   # canned response — GATEWAY_DRY_RUN is on; don't draw conclusions from `parsed`


def load_prompt(name: str) -> tuple[str, str]:
    """`name` like 'sift.v1' -> (version, template_text)."""
    path = _PROMPTS / f"{name}.md"
    if not path.exists():
        raise FileNotFoundError(f"no prompt template: {path}")
    return name, path.read_text(encoding="utf-8")


class GatewayClient:
    def __init__(self, model_id: str | None = None):
        self.model_id = model_id or settings.cip_model

    def complete_json(
        self,
        *,
        prompt_name: str,
        schema: Type[T],
        redacted_content: str,
        variables: dict | None = None,
        max_tokens: int = 4000,
    ) -> GatewayResult:
        assert_clean(redacted_content)
        version, template = load_prompt(prompt_name)
        system = template
        user = (variables or {}).get("instructions", "") + "\n\n" + redacted_content
        cache_input = json.dumps({"sys": system, "user": user}, sort_keys=True)

        # Dry run short-circuits before any external call (no model, no cache/Redis).
        if settings.gateway_dry_run:
            stub = _dry_run_stub(schema)
            return GatewayResult(schema.model_validate(stub), json.dumps(stub),
                                 version, self.model_id, 0, 0, 0.0, cached=False, dry_run=True)

        hit = cache.get(version, cache_input)
        if hit is not None:
            parsed = schema.model_validate(hit)
            return GatewayResult(parsed, json.dumps(hit), version, self.model_id, 0, 0, 0.0, cached=True)

        text, in_tok, out_tok = self._call(system, user, max_tokens)
        try:
            payload = json.loads(_strip_fences(text))
            parsed = schema.model_validate(payload)
        except (json.JSONDecodeError, ValidationError) as e:
            raise GatewayResponseError(f"model response failed validation: {e}\n---\n{text[:2000]}")

        cache.put(version, cache_input, payload)
        cin, cout = _PRICE.get(self.model_id, (0, 0))
        cost = in_tok / 1e6 * cin + out_tok / 1e6 * cout
        return GatewayResult(parsed, text, version, self.model_id, in_tok, out_tok, round(cost, 4), cached=False)

    def _call(self, system: str, user: str, max_tokens: int) -> tuple[str, int, int]:
        # Imported here so the SDK is only loaded inside the gateway.
        import anthropic

        client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                msg = client.messages.create(
                    model=self.model_id,
                    max_tokens=max_tokens,
                    system=system,
                    messages=[{"role": "user", "content": user}],
                )
                text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
                return text, msg.usage.input_tokens, msg.usage.output_tokens
            except anthropic.APIStatusError as e:  # 429 / 5xx
                last_err = e
                time.sleep(2 ** attempt)
            except anthropic.APIError as e:
                raise GatewayResponseError(str(e))
        raise GatewayResponseError(f"model call failed after retries: {last_err}")


class GatewayResponseError(RuntimeError):
    pass


def _strip_fences(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t
        t = t.rsplit("```", 1)[0]
    return t.strip()


def _dry_run_stub(schema: Type[BaseModel]) -> dict:
    """Minimal valid payload so the pipeline can be wired without spend."""
    name = schema.__name__
    if name in ("SiftAssessment", "HolisticAssessment"):
        base = {
            "mandatory_checks": [],
            "criterion_scores": [],
            "summary": "DRY RUN — gateway_dry_run is on; no model was called.",
        }
        if name == "HolisticAssessment":
            base |= {"changed_since_sift": "", "open_questions": [], "source_conflicts": []}
        return base
    if name == "CvProfile":
        return {
            "stated_name_token": "",
            "education": [], "work_history": [], "skills": [],
            "certifications": [], "languages": [], "provenance": [],
            "sql_evidence": "none",
            "notes": "DRY RUN — gateway_dry_run is on; no model was called.",
        }
    if name == "RubricDraft":
        return {
            "mandatory": [],
            "criteria": [{
                "key": "placeholder_criterion", "weight": 1,
                "text": "DRY RUN — gateway_dry_run is on; no model was called. "
                        "Replace this before approving the rubric.",
            }],
            "oad_mapping": {},
            "bands": {},
        }
    return {}
