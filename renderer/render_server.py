#!/usr/bin/env python3
"""Local resume renderer for the n8n Job Agent.
POST /render  (JSON resume_data)  -> PDF bytes, using the verified template engine.
GET  /health  -> ok
If content overflows one page, it trims the last bullet of the longest job
(never below 2 bullets) and re-renders. It never adds or rewrites content.
"""
import contextlib, io, json, os, sys, tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from generate_resume import generate  # noqa: E402

HOST, PORT = os.environ.get("RENDER_HOST", "127.0.0.1"), int(os.environ.get("RENDER_PORT", "8765"))


CP1252 = "€‚ƒ„…†‡ˆ‰Š‹ŒŽ‘’“”•–—˜™š›œžŸ"
ODD = {"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2212": "-", "\u00ad": "-",
       "\u00a0": " ", "\u2007": " ", "\u2009": " ", "\u200a": " ", "\u202f": " "}


def font_safe(v):
    """Replace characters Helvetica can't draw (they render as black boxes)."""
    if isinstance(v, str):
        v = "".join(ODD.get(ch, ch) for ch in v)
        return "".join(ch for ch in v if ord(ch) < 256 or ch in CP1252)
    if isinstance(v, list):
        return [font_safe(x) for x in v]
    if isinstance(v, dict):
        return {k: font_safe(x) for k, x in v.items()}
    return v


def render(data):
    """Render one page: trim if it overflows, then spread leftover space so there's no empty block at the bottom."""
    import generate_resume as G
    data = font_safe(data)
    base = {"top_start": 25.0, "bullet_gap": 3.5, "section_gap": 2.0, "job_gap": 0.0, "pin_footer": True}
    limit = G.PAGE_H - G.FOOTER_BLOCK - 4

    def draw(layout):
        G.LAYOUT.update(layout)
        fd, path = tempfile.mkstemp(suffix=".pdf")
        os.close(fd)
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                end = G.generate(data, path)
            with open(path, "rb") as f:
                return f.read(), end
        finally:
            os.remove(path)

    trims = 0
    pdf, end = draw(base)
    # Overflow: trim least-critical bullets first (the AI orders bullets most-relevant first,
    # so the last bullet goes). Order: Gamma AI -> Beta Consulting -> Acme Analytics, never below the floors.
    jobs = data.get("experience", [])
    plan = [(2, 2), (1, 3), (0, 5), (1, 2), (0, 4)]  # (job index, keep at least)
    while end > limit and trims < 8:
        for idx, floor in plan:
            if idx < len(jobs) and len(jobs[idx].get("bullets", [])) > floor:
                jobs[idx]["bullets"].pop()
                break
        else:
            break
        trims += 1
        pdf, end = draw(base)
    leftover = limit - end
    if leftover > 3:
        jobs = data.get("experience", [])
        n_bullets = max(1, sum(len(j.get("bullets", [])) for j in jobs))
        fill = dict(base)
        fill["bullet_gap"] = base["bullet_gap"] + min(4.0, leftover * 0.55 / n_bullets)
        fill["section_gap"] = base["section_gap"] + min(8.0, leftover * 0.25 / 4)
        fill["job_gap"] = min(12.0, leftover * 0.20 / max(1, len(jobs) - 1))
        pdf2, end2 = draw(fill)
        if end2 <= limit:
            pdf, end = pdf2, end2
            # still a gap at the bottom: move the whole page down a little (header starts lower)
            gap = limit - end2
            if gap > 4:
                fill2 = dict(fill)
                fill2["top_start"] = base["top_start"] + min(14.0, gap)
                pdf3, end3 = draw(fill2)
                if end3 <= limit:
                    pdf, end = pdf3, end3
    G.LAYOUT.update(base)
    return pdf, trims


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self._send(200, b"ok", "text/plain")
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        if self.path != "/render":
            return self._send(404, b"not found", "text/plain")
        try:
            n = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(n) or b"{}")
            if "data" in data and "experience" not in data:
                data = data["data"]
            pdf, trims = render(data)
            self._send(200, pdf, "application/pdf",
                       {"Content-Disposition": 'attachment; filename="resume.pdf"', "X-Trimmed-Bullets": str(trims)})
        except Exception as e:  # report, never crash the server
            self._send(500, json.dumps({"error": str(e)}).encode(), "application/json")

    def log_message(self, fmt, *args):
        sys.stdout.write("%s - %s\n" % (self.address_string(), fmt % args))


if __name__ == "__main__":
    print(f"Resume renderer listening on http://{HOST}:{PORT}")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
