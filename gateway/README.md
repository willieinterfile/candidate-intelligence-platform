# gateway/

The only package that calls Claude. One door, so "only redacted text leaves the
box" is auditable.

```
redaction.py   redact(text, known_identifiers) -> RedactionResult ; rehydrate(text, token_map)
schemas.py     pydantic models responses MUST validate against (SiftAssessment, ...)
cache.py       keyed on (prompt_version, sha256(redacted_input)) — no PII in keys
client.py      GatewayClient.complete_json(prompt_name, schema, redacted_content, ...)
prompts/
  rubric.v1.md       job description -> draft screening rubric (hiring manager then edits + approves)
  sift.v1.md         blind candidate scoring
  oad_chart.v1.md    reading the OAD page-2 chart crop (fallback if no Harris data feed)
```

## Rules for callers

1. Redact **before** building the payload. Pass `redacted_content` only.
   `client` calls `assert_clean()` and refuses an obvious leak, but that is a
   backstop, not your redaction step.
2. One `prompt_name` (= version) per requisition run. It is recorded on every
   `assessment` row so a run is reproducible.
3. Validate — `complete_json` raises `GatewayResponseError` if the model's JSON
   doesn't fit the schema. Treat that as "retry or send to a human", never store
   a partial.
4. After a call, write an `audit.record(action="gateway.call", ...)` with the
   `GatewayResult` token counts and `prompt_version` (no content).
5. Set `GATEWAY_DRY_RUN=true` in the environment to wire the pipeline
   end-to-end without spending on the model (the gateway returns a minimal valid
   response).

## Cross-border note

The redacted text is the only thing that leaves South Africa, under the
Anthropic DPA with zero retention (design doc §08). The OAD chart crop is an
image — crop it to the chart only (no name/ID) before it reaches here, or,
better, get the trait scores from Harris as data and never send the image.
