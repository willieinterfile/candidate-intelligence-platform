# OAD Survey — parser specification

Instrument: **OAD Survey** (Organization Analysis & Design, © OAD LLC),
administered through Harris. Interfile uploads the result PDF per candidate.

Reference sample: `OAD Survey Results - Willie Engelbrecht - Jul 6, 2024 (2928527).pdf`
— 9 pages, consistent layout, has a real text layer.

> **What OAD measures:** work-behaviour *temperament* and *perceived job
> behaviour*. The report itself repeatedly states that skill, education,
> experience and intelligence are **not measured**. The parser must carry that
> caveat into every downstream use: OAD evidence can move a **fit / temperament**
> score only, never a technical-competency score.

---

## Ask Harris first

Can they export the trait scores as **data** (CSV / JSON / API)? The numeric
positions on the trait chart (page 2) are only in the chart *image* — parsing
them means a vision read of that page. A data feed removes that, removes the
last cross-border edge case, and is more reliable. **Prefer the feed; build the
PDF parser as the fallback.**

---

## Page map

| Page | Content | Extract |
|---|---|---|
| 1 | Cover | — |
| 2 | **Profile** header block + two trait charts (images) | metadata (below); chart values (vision or feed) |
| 3 | **Summary** (bullets) + **Work Environment Needs** (bullets) | both lists, verbatim bullets |
| 4 | Work Environment Needs continued + **Motivating Needs** (bullets) | both lists |
| 5–6 | **Traits** — narrative, one paragraph per trait dimension | full text, paragraph-split, section = `traits` |
| 7–8 | **Perceived Job Behaviors** — narrative | full text, paragraph-split, section = `job_behaviors` |
| 9 | Work Environment & Motivating Needs — generic explanatory boilerplate | ignore (identical every report) |

Every page 2–9 repeats a header: candidate name + `#<survey_id>` (e.g. `#2928527`)
and a `Page X of 9` footer. Use the id as the primary key for the report.

---

## Fields to capture

```yaml
oad_report:
  survey_id: "2928527"              # from "#2928527", appears on every page
  candidate_name: "..."             # header — redact before any gateway call
  date_completed: 2024-07-06
  admin_type: "Employee"            # "Employee" | "Applicant" | ...
  survey_language: "en"
  # header block, page 2:
  position_current: "Technical Account Manager"
  job_title: "Technical Account Manager"
  job_code: "EXC08 - Vice President, Professional Services"
  department: "Interfile"
  company: "Harris Computer"
  location: "Magaliessig"

  # --- job pattern the profile was scored against ---
  trait_pattern: "TECHNICAL-SPECIALIST"      # chart 1 banner
  quadrant: "EXPERT"                          # chart 1 sub-banner

  # --- trait scores, 0-10 each (from feed, or vision read of page 2) ---
  traits:                                     # chart 1 — "TRAITS"
    assertiveness: <0-10>
    extroversion:  <0-10>
    patience:      <0-10>
    detail_oriented: <0-10>
    # OAD derives 3 more dimensions from the narrative; capture if the feed gives them:
    risk_taking:   <0-10 | null>
    logic_vs_feeling: <0-10 | null>
    creativity:    <0-10 | null>
  traits_versatility_level: 32               # "VL=32" under chart 1

  job_behaviors:                              # chart 2 — "PERCEIVED JOB BEHAVIORS"
    assertiveness: <0-10>
    extroversion:  <0-10>
    patience:      <0-10>
    detail_oriented: <0-10>
  job_behaviors_versatility_level: 26        # "VL=26" under chart 2

  # --- narrative + lists ---
  summary_bullets: [ "...", ... ]             # page 3
  work_environment_needs: [ "...", ... ]      # pages 3-4
  motivating_needs: [ "...", ... ]            # page 4
  traits_narrative: [ {para: "..."}, ... ]    # pages 5-6
  job_behaviors_narrative: [ {para: "..."}, ... ]  # pages 7-8

  # --- derived signals ---
  versatility_gap: 6                          # traits_VL - job_behaviors_VL
  # OAD's own rule: if traits_VL is >=10 higher than job_behaviors_VL, flag
  # "may feel underutilised / morale risk". Surface, don't score.
  job_pattern_mismatch: true                  # if job_code/pattern != the requisition's OAD pattern
```

---

## Parsing steps

1. **Text layer.** `pymupdf` per page. Split on the known blue section headings
   (`Summary`, `Work Environment Needs`, `Motivating Needs`, `Traits`,
   `Perceived Job Behaviors`). Strip the repeated name/id header and `Page X of 9`
   footer from every page.
2. **Header block (page 2).** Key–value pairs: `Date completed`, `Admin by`,
   `Type`, `Current Position`, `Survey taken in`, `Job title`, `Job code`,
   `Department/Division`, `Company`, `Location`.
3. **Chart banners & VL.** Regex on page-2 text: `TRAITS - (\w[\w-]*)`,
   `QUADRANT - (\w+)`, `VL=(\d+)` (first = traits, second = job behaviours).
4. **Trait scores.**
   - *If Harris feed available:* take them from the feed, keyed on `survey_id`.
   - *Else:* crop page 2 to the two chart rectangles (fixed layout — no name in
     the crop), send **only the crop** to the gateway with a "read the dot
     position on each 0–10 axis" prompt, validate against the schema.
5. **Lists (pages 3–4).** Each bullet is a line; keep verbatim.
6. **Narrative (pages 5–8).** Paragraph-split; drop the italic explanatory
   preamble paragraph in each section (it is identical across reports — keep a
   fixture to diff against).
7. **Derived signals.** `versatility_gap`, the underutilisation flag, and
   `job_pattern_mismatch` (compare `job_code` / `trait_pattern` against the
   pattern configured for the requisition).

---

## Mapping into the rubric

Done once per requisition at setup, in `rubric.<role>.yml` under `oad_mapping`.
Each OAD dimension / need maps to a rubric **fit** criterion with a direction.

Example for the DHA consultant role:

```yaml
oad_mapping:
  detail_oriented:        { criterion: sop_sla_discipline, direction: positive }
  patience:               { criterion: sop_sla_discipline, direction: positive, note: "low patience = urgency, good for outages but watch repetitive-task tolerance" }
  needs:"avoid repetitious tasks":
                          { criterion: role_fit_risk, direction: negative, note: "the job has a large repetitive-logging component" }
  extroversion:           { criterion: phone_customer_comfort, direction: positive }
  versatility_gap>=10:    { flag: underutilisation_risk }
```

Rules the scorer enforces:

- OAD adjusts **confidence** on fit criteria; it never sets a technical score.
- If `job_pattern_mismatch` is true, OAD evidence is attached but **down-weighted
  and flagged** — the report was benchmarked against the wrong role.
- The registered-practitioner feedback note (HPCSA scope) must be attached to the
  candidate record before the holistic stage will run.

---

## Open items

- Confirm OAD's **HPCSA classification** and who provides the registered
  psychometrist / psychologist interpretation, at which stage.
- Get **3–5 more sample reports** (different patterns / quadrants) to lock the
  parser against layout variants — the fixture set.
- Confirm whether Harris can set up a **job pattern for the DHA agent role** so
  candidates are benchmarked correctly, not against a generic pattern.
