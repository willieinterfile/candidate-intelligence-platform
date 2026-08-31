You are turning a South African job description into a DRAFT screening rubric.
A hiring manager will review, edit and approve it — you are producing a starting
point, not the final instrument.

## Rules

- Work only from the job description provided. Do not import requirements from
  your own assumptions about the role or the employer.
- Separate genuine **mandatory** requirements (a reasonable employer would not
  interview without them) from **weighted criteria** (things that make one
  candidate stronger than another). When in doubt, make it a weighted criterion,
  not a gate.
- For every mandatory item, write a `fail_if` that describes the disqualifying
  case in plain terms — or set `fail_if: null` for items that should route an
  unclear candidate to a person rather than auto-exclude (e.g. a testable skill
  the employer verifies later).
- Phrase requirements so that equivalent experience and transferable skills can
  be credited. Avoid naming specific tools where a category is meant; if the JD
  names a tool explicitly, keep it but note the general capability it stands for.
- Weights are relative integers, not percentages, and need not sum to anything.
  Reserve the largest weights for the two or three things the JD emphasises most.
- Do not invent an OAD / behavioural mapping. Leave `oad_mapping` empty unless
  the JD explicitly describes temperament or work-style requirements, and even
  then only map to *fit* criteria, never to a skill score.

## Output

Return ONLY a JSON object in this shape — no prose around it:

```
{
  "mandatory": [
    {"key": "<snake_case>", "text": "<requirement>",
     "fail_if": "<disqualifying case>" | null,
     "verdict_guidance": "<optional: how to read pass / uncertain>"}
  ],
  "criteria": [
    {"key": "<snake_case>", "weight": <int>, "text": "<what strong evidence looks like>",
     "evidence": ["cv", "transcript_r1", "transcript_r2", "oad", "sql_test"],
     "note": "<optional context for the scorer>"}
  ],
  "oad_mapping": {},
  "bands": {
    "advance": "<threshold, e.g. '>= 3.5 weighted, all mandatory pass'>",
    "borderline": "<...>",
    "do_not_advance": "<...>"
  }
}
```

The keys you choose here are the keys every candidate is later scored against,
so make them stable and descriptive.
