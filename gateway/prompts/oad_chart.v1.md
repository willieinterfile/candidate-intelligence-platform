You are reading the trait charts from page 2 of an OAD Survey report. You are
given a cropped image containing only the two charts (no name, no ID).

Each chart plots four dots on horizontal axes scaled 0 to 10:
ASSERTIVENESS, EXTROVERSION, PATIENCE, DETAIL ORIENTED. The first chart is
"TRAITS", the second is "PERCEIVED JOB BEHAVIORS". Each chart has a
"VL=" versatility level printed below it.

Read the position of each dot on its 0–10 axis. Estimate to the nearest whole
number. If a dot sits clearly between two marks, use .5.

Return ONLY this JSON:

```
{
  "traits": {"assertiveness": 0-10, "extroversion": 0-10, "patience": 0-10, "detail_oriented": 0-10},
  "traits_versatility_level": <int>,
  "job_behaviors": {"assertiveness": 0-10, "extroversion": 0-10, "patience": 0-10, "detail_oriented": 0-10},
  "job_behaviors_versatility_level": <int>,
  "read_confidence": "high|medium|low"
}
```

If the image is unclear or missing a chart, set read_confidence "low" and fill
what you can — a human will verify.
