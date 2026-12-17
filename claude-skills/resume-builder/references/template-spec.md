# Resume Template — Measured Spec

Reverse-engineered from the reference PDF using `pdfplumber` (exact character
geometry, colors, line/rect coordinates). If the template ever needs to
change, re-measure with the snippet at the bottom of this file rather than
eyeballing new values — the whole point of this skill is pixel consistency.

## Page
- Letter, 612 x 792 pt
- Content margins: `x0 = 30.24`, `x1 = 581.76` (content width `551.52`)

## Colors
| Name | Hex | Used for |
|---|---|---|
| `COLOR_NAME` | `#0D0D0D` | Name header |
| `COLOR_NAVY` | `#1F4E8C` | Section headers, job titles, heavy dividers, bullet markers in boxes, star icons |
| `COLOR_BODY` | `#3D3D3D` | Bullet body text, job dates, company description lines |
| `COLOR_GRAY` | `#666666` | Contact line, company names, footer text |
| `COLOR_BOX_FILL` | `#D6E4F7` | Shaded box fill, light dividers between job entries |

## Fonts
Base-14 only (Helvetica, Helvetica-Bold, Helvetica-Oblique) — no embedded
fonts, so it renders identically everywhere without font substitution risk.

| Element | Font | Size |
|---|---|---|
| Name | Helvetica-Bold | 21 |
| Contact line | Helvetica | 8 |
| Section headers | Helvetica-Bold | 9 |
| Job title | Helvetica-Bold | 9 |
| Job dates (right-aligned) | Helvetica | 7.6 |
| Company name | Helvetica-Oblique | 7.5 |
| Company description | Helvetica-Oblique | 7.2 |
| Award/promotion line | Helvetica-Oblique | 7.2 |
| Bullets | Helvetica (bold lead-in optional) | 7.8 |
| Core competencies items | Helvetica | 7.5 |
| Certifications line | Helvetica / Helvetica-Bold | 7.5 |
| Footer | Helvetica-Oblique | 6.5 |

## Structural rules (measured)
- Section header → its own heavy navy divider (1.2pt): divider sits **21pt**
  below the header text's top edge (widened from the original 18.3pt per
  feedback — a bit more breathing room). Applies to SUMMARY, EXPERIENCE, CORE
  COMPETENCIES & TOOLS, CERTIFICATIONS & EDUCATION.
- No divider between the end of one section's content and the next header —
  only between the header and its own content.
- Between individual job entries inside EXPERIENCE: a light divider (0.5pt,
  `COLOR_BOX_FILL`), not a heavy one.
- CORE COMPETENCIES & TOOLS renders inside a shaded box (`COLOR_BOX_FILL`
  fill) in a strict **3-equal-column grid** (`CONTENT_W / 3` per column),
  each item prefixed with a `›` marker in navy, row height ~13.5pt.
- CERTIFICATIONS & EDUCATION also renders inside a shaded box. Left column:
  bulleted lines (`•` navy marker). Right column: **first row bold + near-
  black** (the degree line), **subsequent rows italic + gray** (the
  institute/dates line). This asymmetry is intentional and verified against
  the reference — don't make both rows the same style.
- Awards / promotions inside a job entry get a small **vector-drawn 5-point
  star** (not a ZapfDingbats glyph — dingbat glyphs depend on the font
  fallback the PDF viewer has installed and render inconsistently; a drawn
  polygon is guaranteed identical everywhere), navy-filled, followed by
  italic gray text.
- Bullet lines support **inline bold** via `**text**` markup — the original
  bolds a short lead-in phrase (the key action/impact) at the start of most
  bullets, e.g. `**Served as sole functional owner** of the Atlas AI
  platform...`. This is a genuine style element of the template, not
  incidental — reproduce it when tailoring bullets for a new resume.
- **All wrapped paragraph text is fully justified** (summary, bullets,
  company description lines) — every line except a paragraph's last line is
  stretched so its right edge sits flush on the content margin, exactly like
  the reference PDF. This is done by distributing extra space evenly across
  each line's inter-word gaps at draw time (see `draw_wrapped` /
  `wrap_segments` in the script) — never by justifying via reportlab
  Platypus, which this template deliberately avoids.
- **Mixed-font-size text sharing one visual line must share one baseline,
  not one "top."** E.g. the job title (9pt bold) and its right-aligned date
  (7.6pt regular) sit on the same line in the reference — if you compute
  each one's y-position from its own font size independently, the smaller
  text visibly floats above the baseline. Always pass `baseline_size=`
  (the larger of the sizes sharing the line) to `draw_left`/`draw_right`/
  `draw_wrapped` for any such shared line. This also applies to the
  Certifications & Education box's degree/institute row pairing.
- Footer: a light divider, then centered italic gray text, then a very thin
  (0.6pt) gray rule at the absolute bottom edge of the page.
- Target is a **single page**. The generator prints a stderr warning if the
  content cursor overflows the page — if you see it, trim bullets/summary
  rather than shrinking fonts (shrinking fonts breaks the pixel-match).

## Re-measuring (if the reference template ever changes)

```python
import pdfplumber
with pdfplumber.open("reference.pdf") as pdf:
    page = pdf.pages[0]
    for c in page.chars:
        ...  # x0, top, size, fontname, non_stroking_color
    for l in page.lines:
        ...  # x0, y0, x1, y1, linewidth, stroking_color
    for r in page.rects:
        ...  # x0, y0, x1, y1, width, height, fill, non_stroking_color
```

`pdfplumber` coordinates for `lines`/`rects` are bottom-origin
(`y0`/`y1` measured from the page bottom); `chars`' `top` is top-origin
(measured from the page top). Convert with `top_equivalent = page_height - y`
when comparing the two coordinate systems, as this file's author had to.
