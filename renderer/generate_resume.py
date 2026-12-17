#!/usr/bin/env python3
"""
generate_resume.py
-------------------
Canvas-level ReportLab generator that reproduces the verified pixel-perfect
resume template (colors, fonts, dividers, shaded boxes, grid layout) reverse
engineered from the reference PDF, while flowing dynamically to fit whatever
content is supplied (variable number of bullets / jobs / competency items).

Usage:
    python generate_resume.py resume_data.json output.pdf

resume_data.json schema — see references/template-spec.md and
references/resume_data.schema.json for the full field list and an example.
"""

import json
import sys
import re
import math

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from reportlab.pdfbase.pdfmetrics import stringWidth

# ---------------------------------------------------------------------------
# VERIFIED TEMPLATE CONSTANTS
# (measured directly off the reference PDF with pdfplumber — do not eyeball
#  new values; if the template ever needs to change, re-measure and update
#  here so every resume generated stays pixel-consistent)
# ---------------------------------------------------------------------------

PAGE_W, PAGE_H = letter  # 612 x 792
MARGIN_X = 30.24
RIGHT_X = 581.76
CONTENT_W = RIGHT_X - MARGIN_X  # 551.52

# Colors (hex, derived from extracted RGB fractions)
COLOR_NAME = "#0D0D0D"        # name / near-black
COLOR_NAVY = "#1F4E8C"        # job titles, section headers, heavy dividers
COLOR_BODY = "#3D3D3D"        # bullet body text, dates, job meta text
COLOR_GRAY = "#666666"        # contact line, company name, footer text
COLOR_BOX_FILL = "#D6E4F7"    # light-blue shaded box fill / light dividers

FONT_REG = "Helvetica"
FONT_BOLD = "Helvetica-Bold"
FONT_ITAL = "Helvetica-Oblique"

SIZE_NAME = 21
SIZE_CONTACT = 8
SIZE_SECTION_HEADER = 9
SIZE_JOB_TITLE = 9
SIZE_JOB_DATE = 7.6
SIZE_COMPANY = 7.5
SIZE_COMPANY_DESC = 7.2
SIZE_AWARD = 7.2
SIZE_BULLET = 7.8
SIZE_COMPETENCY = 7.5
SIZE_CERT = 7.5
SIZE_CERT_SUB = 7.3
SIZE_FOOTER = 6.5

# Divider geometry
HEADER_TO_DIVIDER_GAP = 21.0   # header text top -> heavy divider (widened again per feedback, was 18.3)
HEAVY_DIVIDER_WIDTH = 1.2
LIGHT_DIVIDER_WIDTH = 0.5
BOX_BORDER_WIDTH = 0.8
FOOTER_RULE_WIDTH = 0.6

LEADING_BODY = 11.0            # wrapped-line leading for bullet/summary text
BULLET_INDENT = 9.0            # hanging indent for wrapped bullet lines
COMPETENCY_ROW_H = 13.5
COMPETENCY_COL_W = CONTENT_W / 3.0

TOP_START = 5.0  # "top" distance (from page top) where the name begins

# Adjustable layout (set by render_server.py): header offset, spacing used to fill the page, footer pinned to bottom
LAYOUT = {"top_start": 25.0, "bullet_gap": 3.5, "section_gap": 2.0, "job_gap": 0.0, "pin_footer": True}
FOOTER_BLOCK = 26.0  # space reserved at the page bottom for the footer


def hex_to_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


# ---------------------------------------------------------------------------
# Inline **bold** markup support
# ---------------------------------------------------------------------------

_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")


def parse_inline_bold(text):
    """Split text into (segment_text, is_bold) tuples on **bold** markers."""
    segments = []
    pos = 0
    for m in _BOLD_RE.finditer(text):
        if m.start() > pos:
            segments.append((text[pos:m.start()], False))
        segments.append((m.group(1), True))
        pos = m.end()
    if pos < len(text):
        segments.append((text[pos:], False))
    if not segments:
        segments = [(text, False)]
    return segments


def wrap_segments(segments, font_reg, font_bold, size, max_width):
    """
    Word-wrap a list of (text, is_bold) segments into lines. Each line is a
    list of (word, is_bold) tokens with NO trailing space baked in — spacing
    is computed separately at draw time so lines can be justified.
    """
    tokens = []
    for text, bold in segments:
        for i, word in enumerate(re.findall(r"\S+", text)):
            # punctuation right after a bold lead-in ("**lead** , rest") sticks to the previous word: no stray space
            if i == 0 and tokens and re.match(r"^[,.;:]+$", word):
                tokens[-1] = (tokens[-1][0] + word, tokens[-1][1])
                continue
            if i == 0 and tokens and re.match(r"^[,.;:]", word) and not text[:1].isspace():
                tokens[-1] = (tokens[-1][0] + word[:1], tokens[-1][1])
                word = word[1:]
                if not word:
                    continue
            tokens.append((word, bold))

    space_w = stringWidth(" ", font_reg, size)
    lines = []
    current = []
    current_w = 0.0
    for word, bold in tokens:
        font = font_bold if bold else font_reg
        w = stringWidth(word, font, size)
        projected = current_w + (space_w if current else 0.0) + w
        if current and projected > max_width:
            lines.append(current)
            current = []
            current_w = 0.0
            projected = w
        current.append((word, bold))
        current_w = projected
    if current:
        lines.append(current)
    return lines


class ResumeCanvas:
    def __init__(self, path):
        self.c = canvas.Canvas(path, pagesize=letter)
        self.top = LAYOUT["top_start"]  # cursor, distance from top of page

    # -- coordinate helpers --------------------------------------------------
    def y_for_baseline(self, top, size):
        """Convert a 'distance from top' cursor + font size into a PDF
        baseline y (distance from bottom), matching the measured template
        where a line's text-top sits ~0.8*size above its baseline."""
        return PAGE_H - top - size * 0.87

    def set_fill(self, hexcolor):
        self.c.setFillColorRGB(*hex_to_rgb(hexcolor))

    def set_stroke(self, hexcolor):
        self.c.setStrokeColorRGB(*hex_to_rgb(hexcolor))

    # -- primitive drawing -----------------------------------------------
    def draw_centered(self, text, size, font, color, extra_gap=0):
        self.c.setFont(font, size)
        self.set_fill(color)
        y = self.y_for_baseline(self.top, size)
        self.c.drawCentredString(PAGE_W / 2.0, y, text)
        self.top += size * 1.15 + extra_gap

    def draw_left(self, text, size, font, color, x=None, baseline_size=None):
        x = MARGIN_X if x is None else x
        self.c.setFont(font, size)
        self.set_fill(color)
        y = self.y_for_baseline(self.top, baseline_size or size)
        self.c.drawString(x, y, text)
        return y

    def draw_right(self, text, size, font, color, x=None, baseline_size=None):
        x = RIGHT_X if x is None else x
        self.c.setFont(font, size)
        self.set_fill(color)
        y = self.y_for_baseline(self.top, baseline_size or size)
        self.c.drawRightString(x, y, text)
        return y

    def draw_wrapped(self, text, size, font_reg, font_bold, color,
                      x=MARGIN_X, width=CONTENT_W, leading=LEADING_BODY,
                      baseline_size=None, justify=True):
        """Draw a paragraph (with optional **bold**) wrapped to `width`,
        fully justified like the reference template (every line except the
        last is stretched flush to the right margin), advancing self.top by
        the number of lines consumed. All lines share the same `x` — for a
        hanging-indent bullet, pass the post-marker x and the caller doesn't
        need to indent continuation lines separately, they already line up."""
        segments = parse_inline_bold(text)
        lines = wrap_segments(segments, font_reg, font_bold, size, width)
        self.set_fill(color)
        n_lines = len(lines)
        space_w = stringWidth(" ", font_reg, size)
        for i, line in enumerate(lines):
            is_last = (i == n_lines - 1)
            line_baseline_size = baseline_size if (i == 0 and baseline_size) else size
            y = self.y_for_baseline(self.top, line_baseline_size)
            word_widths = [stringWidth(w, font_bold if b else font_reg, size)
                           for w, b in line]
            total_word_w = sum(word_widths)
            num_gaps = len(line) - 1
            if justify and not is_last and num_gaps > 0:
                gap = (width - total_word_w) / num_gaps
            else:
                gap = space_w
            cx = x
            for idx, (word, bold) in enumerate(line):
                f = font_bold if bold else font_reg
                self.c.setFont(f, size)
                self.c.drawString(cx, y, word)
                cx += word_widths[idx] + gap
            self.top += leading
        return n_lines

    def bullet(self, text, size=SIZE_BULLET, color=COLOR_BODY):
        """A single '• ' bullet with hanging indent, inline **bold** support,
        and full justification (matching the reference template)."""
        self.c.setFont(FONT_REG, size)
        self.set_fill(color)
        y = self.y_for_baseline(self.top, size)
        self.c.drawString(MARGIN_X, y, "\u2022")
        self.draw_wrapped(text, size, FONT_REG, FONT_BOLD, color,
                           x=MARGIN_X + BULLET_INDENT,
                           width=CONTENT_W - BULLET_INDENT)

    # -- structural elements -----------------------------------------------
    def section_header(self, title):
        self.top += LAYOUT["section_gap"]  # gap before a new section header
        self.draw_left(title, SIZE_SECTION_HEADER, FONT_BOLD, COLOR_NAVY)
        divider_top = self.top - SIZE_SECTION_HEADER * 1.15 + HEADER_TO_DIVIDER_GAP
        self.heavy_divider(divider_top)
        self.top = divider_top + 8

    def heavy_divider(self, top):
        y = PAGE_H - top
        self.set_stroke(COLOR_NAVY)
        self.c.setLineWidth(HEAVY_DIVIDER_WIDTH)
        self.c.line(MARGIN_X, y, RIGHT_X, y)

    def light_divider(self, gap_before=6, gap_after=8):
        self.top += gap_before
        y = PAGE_H - self.top
        self.set_stroke(COLOR_BOX_FILL)
        self.c.setLineWidth(LIGHT_DIVIDER_WIDTH)
        self.c.line(MARGIN_X, y, RIGHT_X, y)
        self.top += gap_after

    def shaded_box(self, height):
        """Draw a light-blue shaded box starting at the current cursor,
        with a border-toned top edge, and return the top (for content y)."""
        box_top = self.top
        y_top = PAGE_H - box_top
        y_bottom = y_top - height
        self.set_fill(COLOR_BOX_FILL)
        self.c.rect(MARGIN_X, y_bottom, CONTENT_W, height, stroke=0, fill=1)
        self.set_stroke(COLOR_BOX_FILL)
        self.c.setLineWidth(BOX_BORDER_WIDTH)
        self.c.line(MARGIN_X, y_top, RIGHT_X, y_top)
        return box_top

    def draw_star(self, cx_top_left_x, top, size, color):
        """Draw a small filled 5-point star with its left edge at
        cx_top_left_x and vertically centered on the given `top` text-line
        cursor. Drawn as vector geometry (not a dingbat glyph) so it renders
        identically in every PDF viewer, regardless of embedded fonts."""
        r = size * 0.52
        cx = cx_top_left_x + r
        cy = PAGE_H - top - size * 0.42
        points = []
        for i in range(10):
            ang = math.pi / 2 + i * math.pi / 5
            rad = r if i % 2 == 0 else r * 0.42
            points.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
        p = self.c.beginPath()
        p.moveTo(*points[0])
        for pt in points[1:]:
            p.lineTo(*pt)
        p.close()
        self.set_fill(color)
        self.c.drawPath(p, stroke=0, fill=1)

    def footer_rule_and_text(self, text):
        self.top += 6
        y = PAGE_H - self.top
        self.set_stroke(COLOR_BOX_FILL)
        self.c.setLineWidth(BOX_BORDER_WIDTH)
        self.c.line(MARGIN_X, y, RIGHT_X, y)
        self.top += 8
        self.draw_centered(text, SIZE_FOOTER, FONT_ITAL, COLOR_GRAY)
        # closing thin rule at the very bottom of the page
        self.set_stroke(COLOR_GRAY)
        self.c.setLineWidth(FOOTER_RULE_WIDTH)
        self.c.line(MARGIN_X, 0.6, RIGHT_X, 0.6)

    def save(self):
        self.c.showPage()
        self.c.save()


# ---------------------------------------------------------------------------
# Section builders
# ---------------------------------------------------------------------------

def build_header(rc, data):
    rc.draw_centered(data["name"].upper(), SIZE_NAME, FONT_BOLD, COLOR_NAME,
                      extra_gap=2)
    sep = "   \u2022   "
    contact_line = sep.join(data["contact"])
    size = SIZE_CONTACT
    while size > 6.5 and stringWidth(contact_line, FONT_REG, size) > RIGHT_X - MARGIN_X:
        size -= 0.25  # long contact line (portfolio link added): shrink a touch instead of running off the page
    top = rc.top
    rc.draw_centered(contact_line, size, FONT_REG, COLOR_GRAY, extra_gap=6 + (SIZE_CONTACT - size) * 1.15)
    # clickable email / LinkedIn / portfolio links
    x = PAGE_W / 2.0 - stringWidth(contact_line, FONT_REG, size) / 2.0
    y = rc.y_for_baseline(top, size)
    for i, item in enumerate(data["contact"]):
        w = stringWidth(item, FONT_REG, size)
        url = None
        if "@" in item and " " not in item.strip():
            url = "mailto:" + item.strip()
        elif re.search(r"linkedin\.com|github\.io|https?://", item):
            url = item.strip() if item.strip().startswith("http") else "https://" + item.strip()
        if url:
            rc.c.linkURL(url, (x, y - 2, x + w, y + size), relative=0)
        x += w + stringWidth(sep, FONT_REG, size)


def build_summary(rc, data):
    rc.section_header("SUMMARY")
    rc.draw_wrapped(data["summary"], 7.7, FONT_REG, FONT_BOLD, COLOR_BODY)
    rc.top += 6


def build_experience(rc, data):
    rc.section_header("EXPERIENCE")
    jobs = data["experience"]
    for i, job in enumerate(jobs):
        line_size = max(SIZE_JOB_TITLE, SIZE_JOB_DATE)
        rc.draw_left(job["title"], SIZE_JOB_TITLE, FONT_BOLD, COLOR_NAVY,
                     baseline_size=line_size)
        rc.draw_right(job["dates"], SIZE_JOB_DATE, FONT_REG, COLOR_BODY,
                       x=RIGHT_X, baseline_size=line_size)
        # both title and date sit on the same visual line — advance once
        rc.top += line_size * 1.15
        rc.draw_left(job["company"], SIZE_COMPANY, FONT_ITAL, COLOR_GRAY)
        rc.top += SIZE_COMPANY * 1.15
        if job.get("company_desc"):
            rc.draw_wrapped(job["company_desc"], SIZE_COMPANY_DESC,
                             FONT_ITAL, FONT_ITAL, COLOR_BODY,
                             leading=10.0)
        if job.get("award"):
            rc.draw_star(MARGIN_X, rc.top, SIZE_AWARD, COLOR_NAVY)
            rc.draw_wrapped(job["award"], SIZE_AWARD, FONT_ITAL, FONT_ITAL,
                             COLOR_BODY, x=MARGIN_X + 10.3,
                             width=CONTENT_W - 10.3, leading=10.0)
        rc.top += 4
        for bullet_text in job["bullets"]:
            rc.bullet(bullet_text)
            rc.top += LAYOUT["bullet_gap"]
        if i < len(jobs) - 1:
            rc.light_divider(gap_before=6 + LAYOUT["job_gap"] / 2, gap_after=8 + LAYOUT["job_gap"] / 2)
    rc.top += 4


def build_competencies(rc, data):
    rc.section_header("CORE COMPETENCIES & TOOLS")
    items = data["core_competencies"]
    n_rows = (len(items) + 2) // 3
    box_h = n_rows * COMPETENCY_ROW_H + 12
    box_top = rc.shaded_box(box_h)
    rc.top = box_top + 9
    for r in range(n_rows):
        row_items = items[r * 3:r * 3 + 3]
        for ci, item in enumerate(row_items):
            x = MARGIN_X + ci * COMPETENCY_COL_W + 4.6
            rc.c.setFont(FONT_REG, SIZE_COMPETENCY)
            rc.set_fill(COLOR_NAVY)
            y = rc.y_for_baseline(rc.top, SIZE_COMPETENCY)
            rc.c.drawString(x, y, "\u203a")  # › marker
            rc.c.setFont(FONT_REG, SIZE_COMPETENCY)
            rc.set_fill(COLOR_BODY)
            rc.c.drawString(x + 6.5, y, item)
        rc.top += COMPETENCY_ROW_H
    rc.top = box_top + box_h + 12


def build_certifications(rc, data):
    rc.section_header("CERTIFICATIONS & EDUCATION")
    lines = data["certifications_education"]
    box_h = len(lines) * 12 + 12
    box_top = rc.shaded_box(box_h)
    rc.top = box_top + 9
    right_x = MARGIN_X + CONTENT_W * 0.55
    for idx, line in enumerate(lines):
        row_top = rc.top
        right_size = SIZE_CERT if idx == 0 else SIZE_CERT_SUB
        line_size = max(SIZE_CERT, right_size)
        rc.c.setFont(FONT_REG, SIZE_CERT)
        rc.set_fill(COLOR_NAVY)
        y = rc.y_for_baseline(row_top, line_size)
        rc.c.drawString(MARGIN_X, y, "\u2022")
        left = line.get("left", "")
        right = line.get("right", "")
        rc.set_fill(COLOR_BODY)
        rc.top = row_top
        rc.draw_wrapped(left, SIZE_CERT, FONT_REG, FONT_BOLD, COLOR_BODY,
                         x=MARGIN_X + BULLET_INDENT,
                         width=right_x - MARGIN_X - BULLET_INDENT, leading=11,
                         baseline_size=line_size, justify=False)
        rc.top = row_top
        if right:
            # first education/cert row's right column renders bold+dark
            # (degree line); later rows render italic+gray (institute line) —
            # matches the verified reference template exactly.
            r_font = FONT_BOLD if idx == 0 else FONT_ITAL
            r_color = COLOR_NAME if idx == 0 else COLOR_BODY
            rc.c.setFont(r_font, right_size)
            rc.set_fill(r_color)
            ry = rc.y_for_baseline(row_top, line_size)
            rc.c.drawString(right_x, ry, right)
        rc.top = row_top + 11
    rc.top = box_top + box_h + 10


def build_footer(rc, data):
    rc.footer_rule_and_text(data["footer"])


def generate(data, out_path):
    """Draws the resume. Returns where the content ends (points from the page top)."""
    rc = ResumeCanvas(out_path)
    build_header(rc, data)
    build_summary(rc, data)
    build_experience(rc, data)
    build_competencies(rc, data)
    build_certifications(rc, data)
    content_end = rc.top
    if LAYOUT.get("pin_footer"):
        rc.top = max(rc.top, PAGE_H - FOOTER_BLOCK)
    build_footer(rc, data)
    rc.save()
    if content_end > PAGE_H - FOOTER_BLOCK:
        sys.stderr.write(
            f"WARNING: content reached {content_end:.0f}pt of {PAGE_H - FOOTER_BLOCK:.0f}pt available "
            "- resume overflowed. Trim bullets/summary length.\n"
        )
    return content_end


def main():
    if len(sys.argv) != 3:
        print("Usage: python generate_resume.py resume_data.json output.pdf")
        sys.exit(1)
    with open(sys.argv[1], "r", encoding="utf-8") as f:
        data = json.load(f)
    generate(data, sys.argv[2])
    print(f"Wrote {sys.argv[2]}")


if __name__ == "__main__":
    main()
