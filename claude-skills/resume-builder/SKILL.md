---
name: "resume-builder"
description: Generate Alex Sample's resume as a pixel-perfect PDF in his verified personal template — Helvetica-only layout with navy section dividers, light-blue shaded boxes for Core Competencies (3-column grid) and Certifications & Education, star-icon award callouts, and bold lead-in bullets. ALWAYS use this skill whenever Alex asks to create, generate, tailor, update, or export a resume/CV, whether for a specific job posting, a specific company, or as a general refresh — do not hand-write a resume in prose, Markdown, or a generic docx/pptx layout instead. Also use it to re-render an existing resume after edits to wording, bullets, or target role.
---

# Resume Builder — Alex Sample's Personal Template

Produces a single-page PDF resume that exactly matches Alex's verified,
pixel-perfect personal template (originally reverse-engineered from a
reference PDF with `pdfplumber`, then rebuilt as a **dynamic** ReportLab
layout engine — so it isn't hardcoded to one resume's content length; it
flows correctly for any set of jobs/bullets while keeping every color, font,
divider, and box exactly as measured).

## When to use this

Any time Alex asks for a resume — a new one, a version tailored to a JD,
an update to an existing one, or just "regenerate my resume." This is his
one true resume template; don't improvise a different visual style, and
don't default to the generic `docx`/`pptx` skills for this — this one
produces the specific look he's already validated.

## Workflow

1. **Check memory first.** Before asking Alex anything, check whether his
   memory files already answer it:
   - `/profile.md` — name, current employer, dates, certifications, contact
     info, education.
   - `/areas/skills-inventory.md` — which experience claims are verified vs.
     which are gaps to avoid overclaiming.
   - `/areas/job-search.md` — target roles/companies, any resume campaign
     context.
   - `/areas/resume-template-engine.md` — prior formatting decisions and
     corrections he's already made (e.g. "Beta Consulting" not
     "a consulting group"; footer wording; header location rules).
   - `/preferences.md` — his standing rules about resume fields (never adding
     UAE-standard fields without asking, never naming an Indian state unless
     he said it or the JD did, output format defaults to PDF, etc). These
     override anything below if they conflict.

2. **Gather the job-specific content.** If Alex gives you a JD or target
   company, tailor the `summary` line, bullet emphasis, and `core_competencies`
   keyword selection to it — but never invent employers, dates, titles, or
   metrics that aren't already verified. Preserve his bold-lead-in bullet
   style (see below) when rewriting.

3. **Score the draft against the JD and close genuine gaps before finalizing**
   — see "ATS scoring & gap-filling questions" below. Don't skip this when a
   JD is in play; a resume that isn't checked against the JD's actual
   requirements is exactly the kind of low-effort output this skill exists
   to avoid.

4. **Build the `resume_data.json`.** Follow the schema shown in
   `references/resume_data.example.json` exactly:
   - `name`, `contact` (list of strings — rendered centered, separated by •)
   - `summary` (one paragraph, plain text; `**bold**` allowed)
   - `experience`: list of `{title, dates, company, company_desc, award
     (optional), bullets[]}` — bullets support inline `**bold**` for the
     lead-in phrase, matching the reference style exactly (see
     `references/template-spec.md`)
   - `core_competencies`: flat list of strings — auto-flows into a 3-column
     grid, so keep it a multiple of 3 for a clean grid (12 or 15 items is
     typical)
   - `certifications_education`: list of `{left, right}` — **only the first
     row's `right` renders bold/dark (the degree line); later rows render
     italic/gray (institute/dates)** — this is intentional, don't reorder
   - `footer`: standard footer string (Alex has a fixed one — check
     `/preferences.md`)

5. **Generate the PDF:**
   ```bash
   python3 scripts/generate_resume.py resume_data.json output.pdf
   ```
   Watch stderr for an overflow warning (means content ran past one page —
   trim bullets/summary, don't shrink fonts to fit).

6. **Save to `/mnt/user-data/outputs/`** using the filename convention from
   memory: `Alex_Sample_Resume - Company - Role Name.pdf`. Then call
   `present_files` so he can see and download it.

7. **Never silently change facts.** Dates, employers, and specific
   metrics must match his verified history — only wording/emphasis/keyword
   selection should shift per JD (per `/areas/resume-template-engine.md`).

8. **Role title on Acme Analytics and Beta Consulting.** When tailoring to a JD, show the
   target role's functional title followed by the official title in brackets,
   e.g. "Product Manager (Senior Analyst)" at Acme Analytics and "Product Manager
   (Analyst)" at Beta Consulting. Drop seniority words from the JD title (Senior,
   Sr., Lead, Principal, Staff, Associate, Junior, roman numerals) so the resume
   never claims a higher level than he held. Only use credible functional
   families (product manager/owner, program/project manager, business/product/
   systems analyst, consultant, delivery/engagement/customer success/account/
   operations manager, scrum master); otherwise keep the official title.
   Gamma AI always stays "Senior Data Analyst".

## ATS scoring & gap-filling questions

Whenever a JD is in play (tailoring for a specific posting/company), don't
just rewrite wording and call it done — actually check coverage and close
real gaps before treating the resume as final.

**1. Extract the JD's hard requirements.** Pull out the concrete
keywords/skills/tools/certs/years-of-experience the JD actually asks for —
not vibes, the literal terms an ATS keyword match would look for (tool
names, methodologies, certifications, domain terms, seniority signals).

**2. Score current coverage.** Check each JD requirement against (a) what's
already in the draft resume and (b) `/areas/skills-inventory.md`'s confirmed
list. Report an approximate match score as
`(requirements clearly covered) / (total requirements)` — be transparent
that this is a rough keyword-coverage estimate, not a real ATS engine's
score, since actual ATS scoring varies by vendor and isn't something either
of us can fully replicate. The target is always 100 — treat anything less
as gaps still worth closing (via steps 3–4 below), not a final answer to
settle for.

**3. Sort every gap into exactly one bucket:**
   - **Confirmed in skills-inventory, just missing from this resume draft**
     — no need to ask, just add it (with real wording, not a keyword-stuffed
     restatement).
   - **Listed as a confirmed gap in skills-inventory** ("never claim without
     further verification") — do not claim it, do not ask about it again,
     and say plainly in your summary that this requirement isn't something
     the resume can honestly cover. Don't let JD pressure override a
     documented gap.
   - **Neither confirmed nor a documented gap** — genuinely unverified.
     This is the bucket that needs Alex's input.

**4. When there's a real score gap from that third bucket, ask — as many
questions as it takes to resolve every one of them, not just one and stop.**
Use `ask_user_input_v0` with clickable multiple-choice options per his
standing preference (never open-ended questions when a clarifying question
is needed). For each unverified requirement, a good default shape is:
"Do you have genuine hands-on experience with X?" with options like
`Yes, hands-on` / `Some exposure, not hands-on` / `No` / `Something adjacent
— let me explain` — then use whatever he confirms, at the depth he confirms
it, exactly as he frames it. Batch related questions together (the tool
supports up to 3 per call) rather than trickling them out one at a time
across many turns.

**5. Only after the real answers are in, finalize the resume and re-report
the score.** Since the target is always 100, don't stop at "good enough" —
if any bucket-3 question remains unasked, ask it before calling the resume
final. If the honest answers still leave the score short of 100, say so
directly — the fix is never to imply experience he doesn't have. A lower
truthful score is always the right outcome over a fabricated higher one.

## Files in this skill

- `scripts/generate_resume.py` — the layout engine. Canvas-level ReportLab
  (not Platypus flowables) so every coordinate, divider, and box is under
  exact control. Read this if you need to add a new content section.
- `references/template-spec.md` — full measured spec (colors, fonts, exact
  divider offsets, box rules, the asymmetric cert-box styling, why the award
  icon is vector-drawn instead of a dingbat glyph). Read this before changing
  any visual constant.
- `references/resume_data.example.json` — a complete, working example (this
  is literally Alex's Gartner resume content) — copy and edit this rather
  than building the JSON from scratch.

## Guardrails carried over from his standing preferences

- Default output format is PDF.
- Never add UAE-standard fields (Nationality, Visa Status, "Based in [X] —
  Open to Relocate") without asking him first, even for UAE-based roles.
- Always render Beta Consulting as "Beta Consulting".
- Never name an Indian state unless he said it or the JD names it verbatim
  — don't infer "Haryana" from "Gurgaon", etc.
- Header location: base it on whatever the JD states — city, state, or
  country. Use only ONE of city/state (city preferred if the JD gives both)
  plus the country — never combine city + state together (e.g.
  "Hyderabad, India", not "Hyderabad, Telangana, India"). If the JD gives no
  location at all, use just "India" — never his actual base city by default.
- Relocation footer/statement should stay generic ("Open to relocation
  within or outside India") — never name a specific city.
- If any of the above is ambiguous for the current request, ask him with
  clickable multiple-choice options rather than an open-ended question.