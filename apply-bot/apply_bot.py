#!/usr/bin/env python3
"""
Job Agent apply helper — runs on your Mac next to n8n.

  POST /apply   (multipart: resume=<pdf>, job=<json>)  fill an application, stop before Submit
  POST /jd      {"url": ...}                          read a job description with a real browser (Naukri)
  GET  /health

It opens a dedicated "Job Agent" Chrome profile, fills every field it has a verified answer for,
attaches the tailored resume, and NEVER clicks a final Submit/Send button. It then watches the page
and reports back to n8n when it sees the confirmation screen after you submit.

  python apply_bot.py            start the server
  python apply_bot.py --login    open the Job Agent Chrome profile to sign in to LinkedIn/Naukri/etc.
  python apply_bot.py --try URL  fill a form once (no Telegram), for testing
"""
import random, collections
import contextlib, email, email.policy, hashlib, json, os, queue, re, sqlite3, unicodedata, sys, threading, time, traceback, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ai_router
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONF = json.loads((HERE / "config.json").read_text())
PROFILE = json.loads((HERE / "profile.json").read_text())
COLLECT_JS = (HERE / "collect.js").read_text()
HOME = Path.home() / "job-hunter"
CHROME_PROFILE = HOME / "chrome-profile"
JD_PROFILE = HOME / "chrome-profile-jd"
RESUMES = HOME / "resumes"
LOG = HOME / "logs" / "apply-bot.log"
for d in (RESUMES, LOG.parent):
    d.mkdir(parents=True, exist_ok=True)

PORT = int(CONF.get("port", 8766))
KEY = CONF["hunt_key"]
N8N = CONF.get("n8n_url", "http://localhost:5678").rstrip("/")
WATCH_MINUTES = int(CONF.get("watch_minutes", 60))

# Buttons the helper must never press.
FORBIDDEN = re.compile(r"\b(submit|send application|send|finish|complete application|confirm and apply|apply now and submit)\b", re.I)
CONFIRM = re.compile(r"(application (has been |was )?(submitted|sent|received|complete)|your application was sent|"
                     r"thank(s| you) for (applying|your application|your interest in)|you('ve| have) (successfully )?applied|"
                     r"we('ve| have) received your application|successfully applied|application submitted)", re.I)


def _security(*args):
    import subprocess
    try:
        r = subprocess.run(["security", *args], capture_output=True, text=True, timeout=15)
        return r.returncode, r.stdout.strip()
    except Exception:
        return 1, ""


def workday_password(host=None):
    """Password for this Workday company from your Mac Keychain (one entry per company site), else your shared one."""
    if host:
        code, pw = _security("find-internet-password", "-s", host, "-a", PROFILE["email"], "-w")
        if code == 0 and pw:
            return pw
    code, pw = _security("find-generic-password", "-a", PROFILE["email"], "-s", "Job Agent Workday", "-w")
    return pw if code == 0 else ""


def new_workday_password(host, company):
    """Creates a strong unique password and saves it in the Keychain BEFORE it's used, so it's never lost."""
    import secrets, string
    alphabet = string.ascii_letters + string.digits
    while True:
        core = "".join(secrets.choice(alphabet) for _ in range(14))
        if any(c.islower() for c in core) and any(c.isupper() for c in core) and any(c.isdigit() for c in core):
            break
    pw = core + secrets.choice("!@#$%&*") + secrets.choice(string.digits)
    _security("add-internet-password", "-U", "-s", host, "-a", PROFILE["email"], "-w", pw, "-r", "htps",
              "-l", f"Workday - {company or host}", "-j", "Created by Job Agent apply helper")
    return pw


def log(*a):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(x) for x in a)
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def post_n8n(path, body, timeout=60):
    req = urllib.request.Request(f"{N8N}/webhook/{path}", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "x-hunt-key": KEY}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        txt = r.read().decode() or "{}"
    try:
        return json.loads(txt)
    except Exception:
        return {}


def post_n8n_multipart(path, fields, files, timeout=120):
    """multipart/form-data POST to an n8n webhook (fields: str values, files: {name: Path})."""
    bnd = "----jobagent" + hashlib.md5(str(time.time()).encode()).hexdigest()
    parts = []
    for k, v in fields.items():
        parts.append(f'--{bnd}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    for k, fp in files.items():
        fp = Path(fp)
        parts.append(f'--{bnd}\r\nContent-Disposition: form-data; name="{k}"; filename="{fp.name}"\r\nContent-Type: application/pdf\r\n\r\n'.encode()
                     + fp.read_bytes() + b"\r\n")
    parts.append(f"--{bnd}--\r\n".encode())
    req = urllib.request.Request(f"{N8N}/webhook/{path}", data=b"".join(parts), method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={bnd}", "x-hunt-key": KEY})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        txt = r.read().decode() or "{}"
    try:
        return json.loads(txt)
    except Exception:
        return {}


TG_SECRET = CONF.get("telegram_secret", "CHANGE_ME_TELEGRAM_SECRET")
TG_HOOK = CONF.get("telegram_webhook", "00000000-0000-4000-8000-000000000001")
OWNER_ID = int(CONF.get("owner_chat_id", 123456789))


def send_to_bot(text):
    """Acts as you in Telegram: a message ("https://…", "/hunt") or a button tap ("cb:hunt:a:<id>")."""
    now = int(time.time())
    me = {"id": OWNER_ID, "is_bot": False, "first_name": "Alex"}
    chat = {"id": OWNER_ID, "type": "private"}
    if text.startswith("cb:"):
        u = {"update_id": now, "callback_query": {"id": str(now), "from": me, "data": text[3:],
             "message": {"message_id": 1, "date": now, "chat": chat, "text": ""}}}
    else:
        u = {"update_id": now, "message": {"message_id": now % 1000000, "date": now, "chat": chat, "from": me, "text": text}}
    req = urllib.request.Request(f"{N8N}/webhook/{TG_HOOK}/webhook", data=json.dumps(u).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": TG_SECRET})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status


RECRUITERS = HOME / "logs" / "recruiters.json"
SEEKER_RE = re.compile(r"(open ?to ?work|#opentowork|i('|’)?m (actively )?(looking|seeking)|i am (actively )?(looking|seeking)|looking for (my next|a new|new|job|opportunit)|back in the job market|seeking (a |new )?(role|opportunit|job)|job seeker|please (refer|help me find)|immediate joiner looking)", re.I)
SEEKER2_RE = re.compile(r"(i am|i'm|i’m) (actively |currently |now |also )?(exploring|open to|looking|seeking|searching|available for)|"
                        r"if you come across|(can|could) (connect|refer) me|refer me|would (genuinely |really )?appreciate (your |any )?(support|referral|leads|help)|"
                        r"(happy|excited|thrilled|proud|delighted) to (share|announce) that i|i have (successfully )?completed my|new milestone|"
                        r"(open|available) (to|for) (new )?(work|roles|opportunit|positions|job)", re.I)
RECRUITER_RE = re.compile(r"(we('| a)re|is|are|currently|now|urgently|actively) hiring|^\W*hiring\b|we are looking for|for (my|our) client|"
                          r"(send|share|email|mail|drop|forward) (us )?(your |the |an? )?(updated |latest )?(cv|resume|résumé|profile)|interested candidates|"
                          r"apply (now|here|at|via|through|on)|job description|\bjd\b|(position|role|designation|location|experience|notice period|openings?)\s*[:\-–]", re.I | re.M)


SEEKER_STRONG_RE = re.compile(r"open ?to ?work|#opentowork|^\W*dear (hr|recruiters?|hiring managers?)\b|give me (one|an?|the) (opportunity|chance)|"
                              r"my name is \w+.{0,200}\b(i am|i'm) (currently )?(pursuing|looking|seeking|a (fresher|graduate|student))|(actively|currently) (exploring|looking|seeking|searching)|"
                              r"(exploring|seeking|looking for) new (career |job )?(opportunit|roles?)|target (job )?roles|preferred (work |job )?location|"
                              r"(sincerely|genuinely|really|truly) appreciate|referral opportunit|back in the job market|"
                              r"if you (know of|come across) any (relevant )?(openings|opportunit|roles)|help me (find|explore|land)", re.I)
RECRUITER_STRONG_RE = re.compile(r"(we('| a)re|is|are|currently|now|urgently|actively) hiring|^\W*hiring\b|we are looking for|for (my|our) client|"
                                 r"(send|share|email|mail|drop|forward) (us )?(your |the |an? )?(updated |latest )?(cv|resume|résumé|profile)|interested candidates|"
                                 r"apply (now|here|at|via|through|on)|job description|\bjd\b", re.I | re.M)


def is_seeker_post(body):
    """Someone looking for a job (open-to-work, a milestone post asking for referrals), not someone hiring."""
    t = re.split(r"\[Text from the post's image or PDF\]", body or "")[0]   # the poster's own words, not a certificate's
    t = re.sub(r"#\w+", " ", t)          # "#Hiring" in a job seeker's hashtags doesn't make it a job post
    if SEEKER_STRONG_RE.search(t):        # "OPEN TO WORK", "actively exploring", "preferred work location": field labels like
        return not RECRUITER_STRONG_RE.search(t)   # "Location:" don't make it a job post, only real hiring words do
    return bool(SEEKER_RE.search(t) or SEEKER2_RE.search(t)) and not RECRUITER_RE.search(t)


def ocr_email_ok(body, text):
    """An email read only from a post's image (a certificate, a letterhead) counts only if that image is a hiring flyer."""
    plain = re.split(r"\[Text from the post's image or PDF\]", text or "")[0]
    if re.search(r"[\w.+-]+@[\w-]+\.", plain):
        return True
    ocr = (text or "")[len(plain):]
    return bool(re.search(r"hiring|vacanc|openings?|we are looking|join (our|the) team|apply|send (your )?(cv|resume)|job (description|role)|position|walk[- ]?in", ocr, re.I))


INDIA_RE = re.compile(r"\b(india|pan[- ]india|bangalore|bengaluru|hyderabad|pune|mumbai|navi mumbai|delhi|new delhi|ncr|gurgaon|gurugram|noida|chennai|kolkata|ahmedabad|jaipur|kochi|indore|chandigarh|coimbatore|thiruvananthapuram|trivandrum|mohali|vadodara|nagpur|lucknow|bhubaneswar|visakhapatnam|mysore|mysuru)\b", re.I)
US_RE = re.compile(r"\b(C2C|W2|H-?1B|green card|GC holders?|USC|bench sales|hotlist|corp[- ]to[- ]corp|USA|U\.S\.A?|United States|EST hours only)\b")
REC_LOCK = threading.Lock()
STATE = {"posts_running": False, "posts_msg": "", "posts_at": ""}


BENCH_RE = re.compile(r"\b(C2C|W2|H-?1B transfer|bench sales|hotlist|corp[- ]to[- ]corp|USC|GC holders?|green card holders?|EST hours only)\b", re.I)
REMOTE_RE = re.compile(r"\b(remote|work from home|wfh|work[- ]from[- ]anywhere|fully[- ]remote|remote[- ]first|100% remote|anywhere in the world)\b", re.I)
# remote, but only for people in another country / time zone / on a US contract: not open to someone in India
REMOTE_BLOCK_RE = re.compile(
    r"(must|need to|needs to|should|required to|has to) (be )?(currently )?(based|located|reside|residing|live|living|sit) in (the )?(us|u\.s\.?|usa|united states|uk|u\.k\.|united kingdom|europe|eu|canada|australia|latam|latin america|emea|americas|north america)\b|"
    r"(authori[sz]ed|eligible|legally (able|allowed)|permitted) to work in (the )?(us|u\.s\.?|usa|united states|uk|united kingdom|eu|europe|canada|australia)\b|"
    r"\b(us|u\.s\.|usa|uk|eu|canada|canadian|american|european) (citizens?|residents?|candidates)( only)?\b|"
    r"\b(remote|wfh)\s*[-–(,:/]?\s*(us|usa|united states|uk|europe|eu|canada|latam|emea|americas|north america)\b|"
    r"\b(est|pst|cst|mst|edt|pdt|cet|gmt|bst)\b[^\n]{0,25}\b(hours|time ?zone|overlap|shift)|\bw-?2\b|\bc2c\b|corp[- ]to[- ]corp|green card|gc holders?|\busc\b|1099\b", re.I)


REMOTE_ELSEWHERE_RE = re.compile(r"\b(us|u\.s\.?|usa|united states|uk|united kingdom|europe|european|eu|emea|canada|latam|latin america|americas|"
                                 r"north america|south america|africa|egypt|nigeria|kenya|south africa|brazil|mexico|argentina|colombia|chile|"
                                 r"philippines|filipino|vietnam|vietnamese|malaysia|malaysian|singapore|singaporean|indonesia|thailand|pakistan|"
                                 r"bangladesh|sri lanka|nepal|germany|france|spain|portugal|poland|romania|ukraine|netherlands|ireland|"
                                 r"australia|new zealand|japan|china|korea|turkey|israel)\b", re.I)
REMOTE_OPEN_RE = re.compile(r"\b(india|indian|apac|asia|worldwide|anywhere|global(ly)?|any (country|location|time ?zone)|ist)\b", re.I)


def remote_kind(text):
    """'india' for a remote job in India, 'world' for a remote job open to people in India, '' otherwise."""
    t = re.sub(r"#\w+", " ", text or "")
    t = re.split(r"\[Text from the post's image or PDF\]", t)[0] + " " + " ".join(re.split(r"\[Text from the post's image or PDF\]", t)[1:])
    ms = list(REMOTE_RE.finditer(t))
    if not ms:
        return ""
    strong = re.search(r"fully[- ]remote|100% remote|remote[- ](only|first)|completely remote|permanent(ly)? remote|work from anywhere|"
                       r"(location|work mode|work model|mode|workplace)\s*[:\-–]?\s*(fully )?remote\b", t, re.I)
    if re.search(r"\bhybrid\b|\bonsite\b|\bon-site\b|in[- ]office|work from office|\bwfo\b", t, re.I) and not strong:
        return ""                                   # "Hybrid (2 days remote)", "onsite / remote options": not a remote job
    for m in ms:                                    # "100% REMOTE – LATAM", "Remote from Egypt": remote for somewhere else
        w = t[max(0, m.start() - 60): m.end() + 60]
        if REMOTE_ELSEWHERE_RE.search(w) and not REMOTE_OPEN_RE.search(w):
            return ""
    if REMOTE_BLOCK_RE.search(t):
        return "india" if INDIA_RE.search(t) and not US_RE.search(t) else ""
    return "india" if INDIA_RE.search(t) else "world"


RELOC_RE = re.compile(r"relocation\s*(support|assistance|package|bonus|allowance|benefits?|provided|sponsored|offered|available|will be provided|is provided|covered)"
                      r"|visa\s*(sponsorship|sponsored|support|assistance|will be provided|is provided|provided)|sponsor(ship)?\s+(for\s+)?(a\s+)?(work\s+)?(visa|permit)"
                      r"|will sponsor|work permit\s*(sponsorship|support|provided)|help (you )?relocate|relocate you|relocation\s*[:\-]\s*(yes|provided|available)"
                      r"|(candidates|applicants) (from|in|based in) india (are )?(welcome|can apply|eligible)", re.I)

# ---- several openings in one recruiter post: find the job titles so you can pick which to apply for ----
ROLE_NOUN = re.compile(r"\b(manager|owner|analyst|engineer|developer|consultant|architect|lead|specialist|scientist|designer|tester|administrator|admin|executive|director|head|officer|coordinator|scrum master|strategist|associate|programmer|devops|sre)\b", re.I)
LEAD = re.compile(r"^\s*(?:\d{1,2}\s*[.)\]:-]|[\-•*▪●➤✔✅\U0001F539\U0001F538\U0001F449\U0001F4CC\U0001F535\U0001F7E2⭐✳\U0001F31F\U0001F680\U0001F4BC▶→>]+|(?:role|position|job\s*title|designation|opening|profile|post)\s*\d*\s*[:\-–])\s*(.+)$", re.I)
HIRE = re.compile(r"(?:hiring\s*(?:for|:)?|looking for\s+(?:an?\s+)?|opening for\s+(?:an?\s+)?|vacancy for\s+(?:an?\s+)?)\s*(?:an?\s+)?([A-Za-z][A-Za-z/&+.\- ]{3,60})", re.I)
NOT_ROLE = re.compile(r"^(mandatory|skill|title|experience|exp|location|skills?|salary|ctc|notice|qualification|education|budget|mode|work mode|interview|type|employment|shift|company|client|domain|industry|requirements?|responsibilities|key|must|good to have|apply|send|share|email|contact|note|job id|no\.? of|positions?)\b", re.I)

def norm(s):
    s = unicodedata.normalize("NFKC", s)
    s = re.sub(r"[#*_]+", " ", s)
    s = re.sub(r"[^\w/&+.,()\-– ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()

ROLE_HEAD = re.compile(r"\b(analyst|manager|owner|engineer|consultant|lead|specialist|associate|designer|developer|scrum master|architect|"
                       r"officer|director|head|executive|coordinator|strategist|administrator|scientist|partner|advisor|expert|planner|tester|master)s?\b", re.I)


ROLE_STOP = {"what", "does", "do", "did", "is", "are", "was", "were", "a", "an", "the", "we", "our", "you", "your", "i", "my", "me", "us",
             "for", "as", "to", "hiring", "join", "become", "be", "being", "need", "needs", "looking", "seeking", "want", "wants", "how", "why",
             "who", "when", "where", "this", "that", "these", "those", "their", "its", "at", "in", "on", "with", "by", "from", "about", "like",
             "actually", "now", "urgently", "immediate", "immediately", "opening", "openings", "role", "position", "vacancy", "job", "jobs",
             "if", "any", "every", "great", "amazing", "awesome", "exciting", "dream", "next", "new", "meet", "hey", "hi", "hello", "alert", "urgent"}


def tidy_role(role):
    """A plain job title: no numbering, leading "The / The role of / Hiring", trailing "Jobs / Openings / Role";
    of several titles joined by "&" or "/", the first one."""
    t = re.sub(r"\s+", " ", str(role or "")).strip()
    t = re.sub(r"^[^A-Za-z]+", "", t)                       # 1. / 1) / keycap digits / bullets / emoji
    m = re.search(r"\bhiring\b\s*(?:for\s+)?(?:an?\s+)?(.+)$", t, re.I)   # "Astrosoftech Hiring Senior Business Analyst"
    if m and ROLE_HEAD.search(m.group(1)) and not re.search(r"\bhiring manager\b", t, re.I):
        t = m.group(1)
    for _ in range(3):
        t = re.sub(r"^(the role of|the position of|role of|position of|opening for|openings? for|hiring for|looking for|"
                   r"we('| a)?re hiring( for)?|we are hiring( for)?|now hiring|hiring|urgent(ly)?|immediate(ly)?|required|wanted|"
                   r"job title|title|role|position|multiple|several|various|for|the|an?)\s*[:\-–]?\s+", "", t, flags=re.I)
    t = re.sub(r"[\s-]+level\b", "", t, flags=re.I)
    t = re.sub(r"(\s+(in|at|for|[-–,|@])?\s*(" + INDIA_RE.pattern[3:-3] + r"|remote|onsite|hybrid|wfh))+\s*$", "", t, flags=re.I)   # "... Analyst Chennai"
    for _ in range(2):
        t = re.sub(r"\s+(jobs?|openings?|vacanc(y|ies)|roles?|positions?|hiring|required|needed|wanted|urgently|opportunit(y|ies))\s*$", "", t, flags=re.I)
    parts = re.split(r"\s+(?:&|and|/|or)\s+|\s*/\s*", t)
    if len([x for x in parts if ROLE_HEAD.search(x)]) >= 2:   # two titles ("Data Analyst & Business Analyst"), not "Sales & Service"
        t = next((x for x in parts if ROLE_HEAD.search(x) and AP_TARGET.search(x)), max((x for x in parts if ROLE_HEAD.search(x)), key=len))   # "Data Analyst & Business Analyst": yours first
    t = t.strip(" .:;,-–|")
    heads = list(ROLE_HEAD.finditer(t))
    if not heads:
        return ""
    # keep only the title itself: "What does a Senior Product Manager" -> "Senior Product Manager"
    m = heads[-1]
    words, out = t[:m.start()].split(), []
    for w in reversed(words):
        if re.sub(r"[^a-z]", "", w.lower()) in ROLE_STOP or len(out) >= 5 or re.search(r"[!?:;]$", w) or (w.endswith(".") and len(w) > 4):
            break
        out.insert(0, w)
    tail = t[m.end():]
    keep = re.match(r"\s+of\s+[\w&/ ]{2,40}$|\s*[–-]\s*[A-Za-z][\w&/ ]{1,40}$|\s*\([^)]{1,30}\)$", tail)
    t = " ".join(out + [m.group(0)]) + (keep.group(0) if keep else "")
    return t.strip(" .:;,-–|")


def clean_title(t):
    t = norm(t)
    t = re.split(r"\s[\-–|]\s|\s\(|\(|,|\s+at\s+|\s+in\s+|\s+for\s+|\s+with\b|\s+cum\b(?=.*\bwith\b)|\bexp\b|\bexperience\b|\d+\s*\+?\s*(?:-\s*\d+\s*)?(?:yrs?|years)|\blocation\b|:", t, flags=re.I)[0]
    t = re.sub(r"^.*?\bis\s+hiring\b\s*(?:for\s+)?", "", t, flags=re.I)
    t = re.sub(r"^(?:title|experienced|urgent(?:ly)?|immediate)\s+", "", t, flags=re.I)
    t = re.sub(r"\s+(?:job\s+descr\w*|online|remote|hybrid|wfh|opening|openings|role|position)\s*$", "", t, flags=re.I)
    t = re.sub(r"\s*\d+\s*[\u2013\-]?\s*$", "", t)
    t = re.sub(r"^(?:we\s*(?:are|re|'re)\s*)?(?:urgently\s+)?(?:hiring|opening|vacancy|role|position|job title)\s*[:\-]?\s*", "", t, flags=re.I).strip(" .-")
    return t

def roles_in_post(text):
    cands = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or len(line) > 140:
            pass
        m = LEAD.match(line)
        if m and len(line) <= 120:
            cands.append(m.group(1))
        elif len(line) <= 70 and ROLE_NOUN.search(norm(line)) and not re.search(r"[.!?]\s*$", line) and len(norm(line).split()) <= 7:
            cands.append(line)
        for h in HIRE.finditer(line):
            cands.append(h.group(1))
    out, seen = [], set()
    for c in cands:
        t = clean_title(c)
        if not (3 <= len(t) <= 60) or not ROLE_NOUN.search(" ".join(t.split()[-2:])) or NOT_ROLE.match(t) or len(t.split()) > 7:
            continue
        if re.search(r"\b(we|you|our|your|i|my|candidates?|immediate|joiners?|team|years?|recruiter|talent acquisition|hr)\b", t, re.I):
            continue
        k = re.sub(r"\b(senior|sr|junior|jr|lead)\b\.?", "", t.lower()).strip()
        k = re.sub(r"\W+", " ", k).strip()
        if k in seen or any(k in s or s in k for s in seen):
            continue
        seen.add(k)
        if t.isupper() and len(t) > 4:   # "CUSTOMER SUCCESS MANAGER" -> "Customer Success Manager" (keeps AI, BA, SAP...)
            t = re.sub(r"\b(Ai|Ml|Ba|Qa|It|Sap|Crm|Ux|Ui|Hr|Pmo|Gtm|Saas|Erp|Bi)\b", lambda m: m.group(1).upper().replace("SAAS", "SaaS"), t.title())
        t = tidy_role(t) or t
        if t not in out:
            out.append(t[:1].upper() + t[1:])
    return out[:8]


# ---- company named in a recruiter post (you approve it before it goes in the PDF name) ----
FREE_MAIL = re.compile(r"@(gmail|yahoo|outlook|hotmail|rediffmail|rediff|proton|protonmail|icloud|live|aol|ymail|zoho)\.", re.I)
CO_BAD = re.compile(r"^(we|our|the|a|an|this|immediate|urgent|urgently|hiring|job|jobs|linkedin|india|hi|hello|dear|role|position|team|company|client|location|remote|hybrid|apply|exciting|great|top|leading|mnc|it|my|looking|follow|greetings|\d+)$", re.I)
CO_TAIL = re.compile(r"[\s,]+(pvt\.?|private|ltd\.?|limited|inc\.?|llp|llc|co\.?|corp\.?|plc|gmbh|job alert|careers?|is|are|has|and)\b.*$", re.I)
CAPW = r"[A-Z0-9][\w&.'+-]*"

def _clean_co(c):
    c = unicodedata.normalize("NFKC", c or "").strip(" .,-–:|#@")
    c = re.sub(r"^#", "", c)
    c = CO_TAIL.sub("", c).strip(" .,-–:|")
    words = c.split()
    while words and CO_BAD.match(words[0]):
        words = words[1:]
    while words and CO_BAD.match(words[-1].strip(".,!")):
        words = words[:-1]
    c = " ".join(words[:4])
    if c.isupper() and len(c) > 4:
        c = c.title()
    if not c or len(c) < 2 or len(c) > 40 or CO_BAD.match(c) or not re.match(r"[A-Za-z0-9]", c):
        return ""
    return c

def company_in_post(text, emails=()):
    t = unicodedata.normalize("NFKC", text or "")
    pats = [
        rf"(?:company(?:\s*name)?|client|organi[sz]ation|employer|hiring\s+company)\s*[:\-–]\s*({CAPW}(?:\s+{CAPW}){{0,3}})",
        rf"(?m)^[^A-Za-z0-9]*({CAPW}(?:\s+{CAPW}){{0,3}})\s+(?i:is|are)\s+(?i:actively\s+|urgently\s+)?(?i:hiring|looking)",
        rf"(?m)^[^A-Za-z0-9]*({CAPW}(?:\s+{CAPW}){{0,2}})\s*[\u2013\-|:]\s*(?i:multiple\s+)?(?i:openings|vacancies|positions|walk-?in)",
        rf"(?i:hiring|join(?:ing)?|opportunity|opportunities|openings?|vacancy|role|future|futures|career)\s+(?i:at|with)\s+({CAPW}(?:\s+{CAPW}){{0,3}})",
        rf"#hiring\s+(?:at\s+)?@?({CAPW}(?:\s+{CAPW}){{0,2}})",
    ]
    for p in pats:
        for m in re.finditer(p, t):
            c = _clean_co(m.group(1))
            if c:
                return c
    for e in emails or []:
        if FREE_MAIL.search(e):
            continue
        dom = e.split("@")[-1].split(".")[0]
        if len(dom) < 3:
            continue
        m = re.search(rf"(?<![@.\w])({re.escape(dom)}[\w&.'-]*(?:\s+{CAPW}){{0,2}})", t, re.I)
        if m:
            c = _clean_co(m.group(1))
            if c:
                return c[0].upper() + c[1:]
    return ""


JOB2REC = {"Applied": "applied", "Ready for review": "draft", "Needs you": "draft", "Applying": "tailoring", "Filling form": "tailoring", "Problem": "failed",
           # put back in your list (a stalled run was reset, or it was skipped): no draft exists, so the post is New again
           "Sent": "new", "Match": "new", "Recruiter post": "new", "Below bar": "new", "Skipped": "new"}


def rec_outcomes():
    """job id -> (state, note) from what actually happened: sent, scheduled in Gmail, or failed (with the reason)."""
    out = {}
    try:
        with REC_LOCK, db() as c:
            _hold_table(c)
            hold = {str(j): (st, at) for j, st, at in c.execute("select job_id, state, send_at from ap_hold order by created")}
            for jid, res, note in c.execute("select job_id, result, note from autopilot_log where kind='email' and job_id != '' "
                                            "and result in ('sent','scheduled','failed','started') order by at, rowid"):
                out[str(jid)] = (res, note or "")
    except Exception as e:
        log("rec outcomes:", e)
        return {}
    meta = meta_all()
    res = {}
    for jid in set(out) | set(meta):
        r, note = out.get(jid, ("", ""))
        h = hold.get(jid)
        m = meta.get(jid) or {}
        if r == "sent" or (h and h[0] == "sent"):
            res[jid] = ("applied", "")
        elif h and h[0] in ("gmail-scheduled", "waiting"):
            res[jid] = ("scheduled", h[1] or "")
        elif r == "failed" and note.startswith("Skipped:"):
            continue
        elif r == "failed":
            res[jid] = ("failed", note)
        elif m.get("last") == "problem" and r != "started":
            res[jid] = ("failed", m.get("note") or "")
    return res


def rec_sync(recs):
    """Post status follows its applications: Applied once every email you drafted from it was sent."""
    jobs = {j.get("id"): j for j in (JOBS["data"].get("jobs") or [])}
    if not jobs:
        return recs
    oc = rec_outcomes()
    for r in recs:
        apps = r.get("apps") or ({(r.get("role") or ""): {"job_id": r["job_id"]}} if r.get("job_id") else {})
        if not apps or r.get("status") == "dismissed":
            continue
        states, changed = [], False
        for role, a in apps.items():
            j = jobs.get(a.get("job_id"))
            st = JOB2REC.get(j.get("status", ""), a.get("state") or r.get("status")) if j else (a.get("state") or r.get("status"))
            pr = PROGRESS.get(str(a.get("job_id"))) or {}
            if st == "new" and (pr.get("state") == "running" or time.time() - float(pr.get("started") or 0) < 1200):
                st = a.get("state") or r.get("status")   # just started: the job list hasn't caught up yet
            o = oc.get(str(a.get("job_id")))
            if pr.get("state") == "running" and st != "applied":
                st = "tailoring"
            elif o and st != "applied":
                st = o[0]                                # what really happened beats the job list's "Needs you" / "Ready for review"
                if o[0] == "failed" and o[1]:
                    a["why"] = o[1][:160]
                if o[0] == "scheduled":
                    a["at"] = o[1]
            elif st == "tailoring" and time.time() - float(pr.get("updated") or 0) > 1800 and (RESUME.get(str(a.get("job_id"))) or {}).get("tries", 0) >= 3:
                st = "failed"; a["why"] = "stopped before finishing"
            if a.get("state") != st:
                a["state"] = st; changed = True
            states.append(st)
        new = "applied" if all(x == "applied" for x in states) else "tailoring" if "tailoring" in states else \
              "scheduled" if "scheduled" in states else "draft" if "draft" in states else "failed" if "failed" in states else \
              "applied" if "applied" in states else "new"
        why = next((a.get("why") for a in apps.values() if a.get("state") == "failed" and a.get("why")), "")
        if new == "failed" and why and r.get("fail_note") != why:
            r["fail_note"] = why; changed = True
        if new != r.get("status") or changed:
            r["status"] = new
            if new == "failed" and why:
                rec_update({"key": r["key"]}, fail_note=why)
            if r.get("apps"):
                r["apps"] = apps
            rec_update({"key": r["key"]}, status=new, **({"apps": apps} if r.get("apps") else {}))
    return recs


NO_SPONSOR_RE = re.compile(r"no (visa )?sponsorship|not (able|in a position) to (offer |provide )?(visa )?sponsor|(cannot|can't|can not|unable to|will not|won't|don't|do not|does not) (offer |provide )?(visa )?sponsor|"
                           r"without (visa )?sponsorship|sponsorship (is )?not (available|offered|provided)|full (\w+ )?working rights|(must|need to|should|will need to) (already )?(have|hold) (the |a |full |valid |existing |current )*(full )?(work(ing)? rights|right to work|work authori[sz]ation|work permit|work visa)|"
                           r"(citizens?|permanent residents?|pr holders?|green card holders?) only|only (citizens|permanent residents|pr holders|locals|local candidates)|locals? only", re.I)


# ---------------- reuse: a resume / email already made for this job (or the exact same JD) is used again, no new AI work ----------------
def jd_key(text):
    t = re.sub(r"[^a-z0-9]+", "", (text or "").lower())[:2500]
    return hashlib.sha1(t.encode()).hexdigest() if len(t) > 80 else ""


def art_save(kind, job_id, jd_text="", path="", data=None, extra_key=""):
    with REC_LOCK, db() as c:
        c.execute("create table if not exists artifacts (kind text, job_id text, jdkey text, k2 text, path text, data text, created text)")
        c.execute("delete from artifacts where kind=? and job_id=? and k2=?", (kind, str(job_id), extra_key))
        c.execute("insert into artifacts values (?,?,?,?,?,?,?)", (kind, str(job_id), jd_key(jd_text), extra_key, str(path or ""),
                  json.dumps(data or {}, ensure_ascii=False), time.strftime("%Y-%m-%d %H:%M")))


def art_find(kind, job_id="", jd_text="", extra_key=""):
    with REC_LOCK, db() as c:
        c.execute("create table if not exists artifacts (kind text, job_id text, jdkey text, k2 text, path text, data text, created text)")
        rows = []
        if job_id:
            rows = c.execute("select path, data, created, job_id from artifacts where kind=? and job_id=? and k2=? order by created desc", (kind, str(job_id), extra_key)).fetchall()
        k = jd_key(jd_text)
        if not rows and k:
            rows = c.execute("select path, data, created, job_id from artifacts where kind=? and jdkey=? and k2=? order by created desc", (kind, k, extra_key)).fetchall()
    for path, data, created, jid in rows:
        if kind != "resume" or (path and Path(path).exists()):
            return {"path": path, "data": json.loads(data or "{}"), "created": created, "job_id": jid}
    return None


def journal_add(job, pdf):
    """Queued applications are written down, so a restart picks them up instead of losing them."""
    try:
        with REC_LOCK, db() as c:
            c.execute("create table if not exists apply_queue (job_id text primary key, job text, pdf text, at real)")
            c.execute("insert or replace into apply_queue values (?,?,?,?)", (str(job.get("id")), json.dumps(job, ensure_ascii=False), str(pdf or ""), time.time()))
    except Exception as e:
        log("journal add:", e)


def journal_done(jid):
    try:
        with REC_LOCK, db() as c:
            c.execute("create table if not exists apply_queue (job_id text primary key, job text, pdf text, at real)")
            c.execute("delete from apply_queue where job_id=?", (str(jid),))
    except Exception as e:
        log("journal done:", e)


def enqueue_apply(job, pdf):
    journal_add(job, pdf)
    TASKS.put(("apply", {"job": job, "pdf": pdf}, None))


def journal_resume():
    """After a restart: applications that were queued or half-done carry on (emails are checked against Gmail Sent first, so nothing goes twice)."""
    try:
        with REC_LOCK, db() as c:
            c.execute("create table if not exists apply_queue (job_id text primary key, job text, pdf text, at real)")
            rows = c.execute("select job_id, job, pdf, at from apply_queue").fetchall()
    except Exception as e:
        log("journal resume:", e)
        return
    for jid, job, pdf, at in rows:
        if time.time() - float(at or 0) > 6 * 3600:
            journal_done(jid)
            continue
        j = json.loads(job)
        j["_resumed"] = True
        progress(jid, "draft" if j.get("applyType") == "email" else "open", "Picking this up again after a restart")
        TASKS.put(("apply", {"job": j, "pdf": Path(pdf) if pdf else None}, None))
        log(f"resuming application {jid} ({j.get('role', '')}) after a restart")


def apply_job(jid, jd_text="", extra=None):
    """Start an application. If a tailored resume already exists for this job (or the same JD), reuse it instead of rebuilding."""
    art = art_find("resume", jid, jd_text)
    if art:
        job = dict(art["data"])
        job.update(id=jid, **(extra or {}))
        when = art["created"][-5:]
        progress(jid, "pdf", f"Reused the resume made at {when} for this {'job' if art['job_id'] == str(jid) else 'same job description'} (no new AI work)")
        meta_set(jid, pdf=Path(art["path"]).name, ats=job.get("ats", ""), reused=True)
        enqueue_apply(job, Path(art["path"]))
        log(f"reuse: resume for {jid} from {art['job_id']} ({art['created']})")
        return "reused"
    send_to_bot("cb:hunt:a:" + str(jid))
    return "built"


def email_facts():
    """Details a recruiter post may ask candidates to put in the email (only used when the post asks)."""
    P_ = PROFILE
    return {
        "Total experience": f"{P_.get('years_experience', 6)}+ years",
        "Current location": f"{P_.get('city') or 'Gurugram'}, {P_.get('country') or 'India'}",
        "Preferred location": "Open to relocation (within or outside India)",
        "Notice period": "Immediate (available to join now)" if re.search(r"immediate", str(P_.get("notice_period")), re.I) else P_.get("notice_period", ""),
        "Current CTC": P_.get("current_ctc", ""),
        "Expected CTC": P_.get("expected_ctc", "Negotiable"),
        "Highest qualification": f"{P_.get('degree', 'B.Tech')}, {P_.get('field_of_study', '')} ({P_.get('graduation_year', '')})",
        "Certifications": P_.get("certifications", ""),
        "LinkedIn": P_.get("linkedin", ""),
        "Portfolio": P_.get("website") or "https://your-handle.github.io",
        "Last company / title": f"{P_.get('current_company', 'Acme Analytics')}, {P_.get('current_title', '')}",
    }


def ocr_png(data):
    """Reads the text in a picture with macOS's built-in Vision OCR (offline). Empty string if unavailable."""
    try:
        import Vision, Quartz
        from Foundation import NSData
        img = Quartz.CGImageSourceCreateImageAtIndex(Quartz.CGImageSourceCreateWithData(NSData.dataWithBytes_length_(data, len(data)), None), 0, None)
        req = Vision.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        req.setUsesLanguageCorrection_(True)
        Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(img, None).performRequests_error_([req], None)
        obs = []
        for o in (req.results() or []):
            c = o.topCandidates_(1)
            if c:
                b = o.boundingBox()
                obs.append((-round(b.origin.y, 2), b.origin.x, str(c[0].string())))
        return "\n".join(t for _, _, t in sorted(obs))
    except Exception as e:
        log("OCR unavailable:", str(e)[:120])
        return ""


DEAL_RE = re.compile(r"(?P<walkin>\bwalk-ins?\b(?!\s*(?:closet|freezer|cooler|shower|wardrobe|clinic))|\bwalkins?\b|\bwalk\s+ins?\s*(?:interviews?|drives?|on\b|at\b|venue|date|timings?|from\b|between\b|are\s+welcome|only)|(?:mode|interview|selection)\s*(?:of\s*interview)?\s*[:\-–]\s*walk\s*-?\s*in)"
                     r"|(?P<six>\b(?:6|six)[\s-]*days?\s*(?:a\s*week|per\s*week|/\s*week|working|work\s*week|in[\s-]office|from[\s-]office|wfo)"
                     r"|\bmon(?:day)?\s*(?:to|-|–|through|till)\s*sat(?:urday)?\b|\b6[\s-]?day\s*work(?:ing)?\s*week|\ball\s*saturdays?\s*(?:are\s*)?working"
                     r"|\bsat(?:urday)?\s*(?:to|-|–|through|till)\s*thu(?:rs?(?:day)?)?\b|\bsun(?:day)?\s*(?:to|-|–|through|till)\s*fri(?:day)?\b)", re.I)

GULF_RE = re.compile(r"\b(uae|u\.a\.e|united arab emirates|dubai|abu dhabi|sharjah|ajman|ksa|kingdom of saudi arabia|saudi arabia|saudi|riyadh|jeddah|jiddah|dammam|khobar|al khobar|neom|qatar|doha|kuwait|oman|muscat|bahrain|manama|gcc)\b", re.I)
# Gulf openings you can't take from India: locals / in-country only, own or transferable visa, nationals only, Arabic required
GULF_LOCAL_RE = re.compile(
    r"\b(?:only|must be|should be|currently)\s+(?:candidates?\s+|applicants?\s+|profiles?\s+)?(?:based|residing|located|available|present)?\s*in\s+(?:the\s+)?(?:uae|u\.a\.e|dubai|abu dhabi|ksa|saudi(?: arabia)?|riyadh|qatar|doha|kuwait|oman|muscat|bahrain|gcc)\b"
    r"|\b(?:uae|saudi|qatari|kuwaiti|omani|bahraini|emirati|gcc)\s+nationals?\s+only\b|\bonly\s+(?:uae|saudi|qatari|kuwaiti|omani|bahraini|emirati|gcc)\s+nationals?\b"
    r"|\b(?:local|in[- ]country)\s+(?:candidates?|applicants?|hires?|hiring|profiles?)\s+only\b|\blocal\s+candidates?\s+(?:are\s+)?preferred\s+only"
    r"|\btransferr?able\s+(?:visa|iqama)\b|\biqama\s+transferr?able\b|\b(?:on|with)\s+(?:a\s+)?visit\s+visa\b|\bown\s+visa\b|\bvisa\s+not\s+provided\b"
    r"|\bnoc\s+(?:is\s+)?(?:required|mandatory|must)\b|\b(?:saudization|saudisation|emiratization|emiratisation|qatarization|qatarisation|kuwaitization|omanization|omanisation)\b", re.I)
ARABIC_RE = re.compile(r"\barabic\s+(?:speakers?|speaking|is\s+(?:a\s+)?(?:must|mandatory|required)|(?:language\s+)?(?:required|mandatory|essential|fluency|proficiency\s+(?:is\s+)?(?:required|mandatory|must)))\b"
                       r"|\b(?:fluent|fluency|proficien\w*)\s+in\s+arabic\b(?!\s+(?:is\s+)?(?:a\s+)?(?:plus|preferred|advantage|nice))|\bbilingual\s*\(?\s*(?:english\s*(?:and|&|/)\s*arabic|arabic\s*(?:and|&|/)\s*english)", re.I)


SKIP_CO_FILE = HOME / "logs" / "skip_companies.json"


def skip_company_note(company="", text="", emails=()):
    """A company you can't apply to right now (e.g. Accenture until 2027-12-14): returns the reason, or ""."""
    try:
        rules = json.loads(SKIP_CO_FILE.read_text())
    except Exception:
        return ""
    today = time.strftime("%Y-%m-%d")
    t = unicodedata.normalize("NFKC", text or "")      # "𝐀𝐂𝐂𝐄𝐍𝐓𝐔𝐑𝐄 𝐈𝐒 𝐇𝐈𝐑𝐈𝐍𝐆" -> "ACCENTURE IS HIRING"
    def head_hit(rx):   # named in the opening lines, and not as someone's background ("experience at Accenture", "ex-Accenture")
        for m in re.finditer(rf"\b(?:{rx})", t[:150], re.I):
            if not re.search(r"(experience|background|worked|working|ex|former|alumni|alumnus|from|like|such as)\W{1,3}(\w+\W{1,3}){0,2}$", t[max(0, m.start() - 30):m.start()], re.I):
                return True
        return False
    for r in rules:
        if not r.get("match") or today > str(r.get("until") or "9999"):
            continue
        rx = r["match"]
        hit = re.search(rf"\b(?:{rx})", company or "", re.I) \
            or any(re.search(rf"(?:{rx})", (e or "").split("@")[-1], re.I) for e in emails or []) \
            or head_hit(rx) \
            or re.search(rf"\b(hiring|recruiting)\s+(for\s+)?(our client\s+|the client\s+)?(?:{rx})\b|\bclient\s*[:\-–]?\s*(?:{rx})\b|"
                         rf"\b(company|organi[sz]ation|employer)\s*[:\-–]\s*(?:{rx})\b|\bjoin\s+(?:{rx})\b|"
                         rf"\b(?:{rx})\b\s+(is|are)\s+(hiring|looking)|\b(?:{rx})\b\s*[|–]", t, re.I)
        if hit:
            return f"{r.get('name', rx)}: not applying until {r['until']} ({r.get('why', 'your rule')})"
    return ""


def deal_note(text):
    """Openings you never want: walk-in interviews, 6-day working weeks, and Gulf roles open only to people already there or Arabic speakers."""
    t = unicodedata.normalize("NFKC", text or "")
    m = DEAL_RE.search(t)
    if m:
        return "Walk-in interview" if m.group("walkin") else "6-day working week"
    if GULF_RE.search(t):
        if GULF_LOCAL_RE.search(t):
            return "Gulf role for locals / people already there only"
        if ARABIC_RE.search(t):
            return "Arabic required"
    return ""


def rec_recheck():
    """Posts kept as 'abroad + relocation' that actually say there is no visa sponsorship are moved to Dismissed (you can restore them)."""
    n = 0
    for r in rec_load():
        dn = deal_note(r.get("text"))
        if dn and r.get("status") in ("new", "failed"):
            rec_update({"key": r["key"]}, status="dismissed", prev_status=r.get("status"), auto_note=dn)
            continue
        if r.get("region") == "Abroad + relocation" and NO_SPONSOR_RE.search(r.get("text") or ""):
            rec_update({"key": r["key"]}, region="Abroad, no sponsorship", **({"status": "dismissed", "prev_status": r.get("status"),
                       "auto_note": "No visa sponsorship"} if r.get("status") in ("new", "failed") else {}))
            n += 1
    if n:
        log(f"recruiter posts: {n} abroad post(s) say no visa sponsorship, moved out")


# Recruiter posts live in a SQLite database (never trimmed or cleaned on restart; a daily backup sits next to it)
DB = HOME / "data" / "jobagent.db"
REC_COLS = ("status", "starred", "category", "region")


@contextlib.contextmanager
def db():
    """One short-lived connection per use: opened, committed and CLOSED (leaked connections used up the file limit)."""
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(DB), timeout=15)
    try:
        c.execute("pragma journal_mode=wal")
        c.execute("create table if not exists recruiters (key text primary key, found text, status text default 'new', starred integer default 0,"
                  " category text default '', region text default '', updated text, data text)")
        c.execute("create table if not exists autopilot_log (at text, kind text, job_id text, role text, company text, email text, result text, note text)")
        yield c
        c.commit()
    finally:
        c.close()


def db_init():
    """First run: move logs/recruiters.json into the database (the file is kept as recruiters.json.migrated). Daily backup."""
    with REC_LOCK, db() as c:
        n = c.execute("select count(*) from recruiters").fetchone()[0]
        if n == 0 and RECRUITERS.exists():
            try:
                old = json.loads(RECRUITERS.read_text())
            except Exception:
                old = []
            for it in old:
                _rec_put(c, it)
            RECRUITERS.rename(RECRUITERS.with_suffix(".json.migrated"))
            log(f"recruiter posts moved into the database: {len(old)}")
    try:
        bak = DB.with_suffix(".bak")
        if not bak.exists() or time.time() - bak.stat().st_mtime > 86400:
            src, dst = sqlite3.connect(str(DB)), sqlite3.connect(str(bak))
            try:
                src.backup(dst)
            finally:
                src.close(); dst.close()
    except Exception as e:
        log("db backup:", e)


def _fix_surrogates(s):
    """Re-join split UTF-16 pairs and replace lone halves (e.g. a styled 𝐁 cut by JS .slice) so sqlite can store the text."""
    return s.encode("utf-16", "surrogatepass").decode("utf-16", "replace") if isinstance(s, str) else s


def _rec_put(c, it):
    it = dict(it)
    it.setdefault("status", "new")
    it["starred"] = 1 if it.get("starred") else 0
    if not it.get("category"):
        it["category"] = (it.get("role") or "").strip().title()
    it.setdefault("region", "")
    c.execute("insert or replace into recruiters (key, found, status, starred, category, region, updated, data) values (?,?,?,?,?,?,?,?)",
              (_fix_surrogates(it["key"]), it.get("found", ""), it["status"], it["starred"], _fix_surrogates(it["category"]), _fix_surrogates(it["region"]),
               time.strftime("%Y-%m-%d %H:%M"), _fix_surrogates(json.dumps(it, ensure_ascii=False))))


def rec_load(limit=None):
    with REC_LOCK, db() as c:
        rows = c.execute("select data, status, starred, category, region from recruiters order by found desc, key"
                         + (f" limit {int(limit)}" if limit else "")).fetchall()
    out = []
    for data, status, starred, category, region in rows:
        it = json.loads(data)
        it.update(status=status, starred=bool(starred), category=category, region=region)
        out.append(it)
    return out


def rec_save(items):
    """Upsert (never deletes): items not in the list stay in the database."""
    with REC_LOCK, db() as c:
        for it in items:
            _rec_put(c, it)


def rec_update(match, **changes):
    with REC_LOCK, db() as c:
        rows = c.execute("select data, status, starred, category, region from recruiters").fetchall()
        for data, status, starred, category, region in rows:
            it = json.loads(data)
            it.update(status=status, starred=bool(starred), category=category, region=region)
            if all(it.get(k) == v for k, v in match.items()):
                it.update(changes)
                _rec_put(c, it)


PROGRESS = {}            # job id -> {"events": [...], "state": running|done|error, "started": t, "updated": t}
PROG_LOCK = threading.Lock()
PROG_FILE = Path.home() / "job-hunter" / "logs" / "progress.json"
PROG_DIRTY = threading.Event()


def progress_load():
    """Live steps survive a restart, so a job in flight isn't mistaken for a lost one."""
    try:
        d = json.loads(PROG_FILE.read_text())
        now = time.time()
        PROGRESS.update({k: v for k, v in d.items() if now - float(v.get("updated") or 0) < 6 * 3600})
    except Exception:
        pass


def progress_saver():
    while True:
        PROG_DIRTY.wait()
        time.sleep(2)
        PROG_DIRTY.clear()
        try:
            with PROG_LOCK:
                data = json.dumps(PROGRESS, ensure_ascii=False)
            tmp = PROG_FILE.with_suffix(".tmp")
            tmp.write_text(data)
            tmp.replace(PROG_FILE)
        except Exception as e:
            log("progress save:", e)


def progress(jid, key, text, state="running"):
    """One step of what the agent is doing right now, shown live in the dashboard."""
    jid = str(jid or "pending")
    now = time.time()
    with PROG_LOCK:
        if jid != "pending" and "pending" in PROGRESS and now - PROGRESS["pending"]["updated"] < 900 and jid not in PROGRESS:
            PROGRESS[jid] = PROGRESS.pop("pending")      # a pasted link got its job id: keep its earlier steps
        p = PROGRESS.get(jid)
        if not p or (p["state"] != "running" and key in ("read", "ats", "open", "settings", "search") and state == "running") \
                or now - p.get("updated", now) > 1800:      # a new run (or one picked up after a long gap) starts its own clock
            p = PROGRESS[jid] = {"events": [], "state": "running", "started": now}
        ev = p["events"]
        if not ev or ev[-1]["key"] != key or ev[-1]["text"] != text:
            ev.append({"key": key, "text": text, "t": now})
            del ev[:-60]
        p.update(state=state, updated=now)
        for k in [k for k, v in PROGRESS.items() if now - v["updated"] > 6 * 3600]:
            PROGRESS.pop(k, None)
    PROG_DIRTY.set()


JOBMETA = HOME / "logs" / "jobmeta.json"
META_LOCK = threading.Lock()


def meta_set(jid, **kv):
    """Per-job details the dashboard shows: resume file, ATS score, last note, fields left for you."""
    if not jid:
        return
    with META_LOCK:
        try:
            m = json.loads(JOBMETA.read_text())
        except Exception:
            m = {}
        m.setdefault(jid, {}).update(kv, at=time.strftime("%Y-%m-%d %H:%M"))
        JOBMETA.write_text(json.dumps(m, ensure_ascii=False))


def meta_all():
    try:
        return json.loads(JOBMETA.read_text())
    except Exception:
        return {}


def report(job, status, note="", unanswered=None):
    meta_set(job.get("id"), last=status, note=note, unanswered=unanswered or [])
    jid = job.get("id")
    if status == "filling":
        progress(jid, "open", "Opening the application in the Job Agent window")
    elif status == "ready":
        progress(jid, "ready", note or "Ready for you", "done")
    elif status == "applied":
        progress(jid, "applied", note or "Applied", "done")
    elif status == "needs_resume":
        progress(jid, "ats", "This job applies on the company's site, so a tailored resume is being built first")
    elif status == "problem":
        progress(jid, "error", note or "Something went wrong", "error")
    log("report", job.get("id"), status, note[:120])
    try:
        post_n8n("hunt-status", {"id": job.get("id"), "status": status, "note": note, "unanswered": unanswered or [],
                                 "url": job.get("url"), "company": job.get("company"), "role": job.get("role"),
                                 "applyType": job.get("applyType")}, timeout=30)
    except Exception as e:
        log("could not reach n8n hunt-status:", e)


# --------------------------------------------------------------------------------------------
# Answers from the profile (rules first, AI only for what's left)
# --------------------------------------------------------------------------------------------
P = PROFILE


def rule_answer(label, kind, options, job, extra=None):
    l = " " + re.sub(r"[^a-z0-9+?]+", " ", label.lower()) + " "
    src = (job.get("applyType") or "")
    has = lambda *ws: any(w in l for w in ws)
    if has("total work experience", "total experience", "overall experience", "total years", "work experience in years", "years of work experience", "total relevant experience", "relevant experience") \
            and not has("in ", "with ") or re.search(r"\btotal (work |it |professional )?experience\b", l):
        return str(P.get("years_experience", ""))
    if has("first name", "given name", "firstname"): return P["first_name"]
    if has("last name", "surname", "family name", "lastname"): return P["last_name"]
    if has("preferred name"): return P["first_name"]
    if re.search(r"\b(full )?name\b", l) and not has("company", "employer", "school", "university", "reference", "manager", "recruiter", "referr"):
        return P["full_name"]
    if has("e mail", "email"): return P["email"]
    if has("country code", "phone code", "dial code", "country phone"): return P["phone_country_code"]
    if has("phone device", "device type"): return "Mobile"
    if has("phone extension", " extension "): return ""
    if has("phone", "mobile", "contact number", "telephone"):
        local = (extra or {}).get("maxLength") == 10 or "workday" in (job.get("url") or "") or has("10 digit", "without country code", "without the country code", "no country code")
        return P["phone_local"] if local else P["phone"]
    A = job_address(job)
    req = bool((extra or {}).get("required"))
    if has("address line 2", "address 2", "address2", "apartment", "suite"): return ""
    if has("address line", "street", "address 1", "address1", "full address", "residential address", "current address", "permanent address", " address "):
        if A: return A["full"] if has("full address", "residential", "current address", "permanent", " address ") and not has("line", "street") else A["line1"]
        return "India" if req else ""
    if has(" state ", "province", "region"): return A["state"] if A else ("India" if req else "")
    if has("postal", "zip", "pin code", "pincode", "postcode"): return A["postal_code"] if A else ""
    if has("previously worked", "previously been employed", "worked for us", "former employee", "ever been employed", "worked here before", "employed by"):
        past = tuple(str(x).lower() for x in P.get("past_employers", []) if str(x).strip())
        comp = (job.get("company") or "").lower()
        return "Yes" if comp and any(p_ in comp for p_ in past) else "No"
    if has("linkedin"): return P["linkedin"]
    if has("github"): return P.get("github", "")
    if has("portfolio", "website", "personal site", "blog"): return P.get("website", "")
    if has("last working day", "last day at", "relieving date", "lwd"): return P.get("last_working_day", "")
    if has("serving notice", "currently on notice", "in notice period"): return "No"
    if has("date available", "available from", "start date", "earliest date", "joining date", "date of joining", "available to start", "earliest start"):
        import datetime
        d = datetime.date.today() + datetime.timedelta(days=1)
        return d.isoformat() if (extra or {}).get("inputType") == "date" else d.strftime("%d %b %Y") + " (immediate joiner)"
    if has("notice period", "how soon can you join", "joining time", "when can you start", "availability to join"):
        return P["notice_period"]
    if has("total experience", "years of experience", "total years", "how many years", "work experience (years", "experience in years", "relevant experience", "years of work experience"):
        ys = P.get("years_by_skill", {})
        hit = sorted((k for k in ys if re.search(r"(^|[^a-z])" + re.escape(k) + r"([^a-z]|$)", l)), key=len, reverse=True)
        if not hit and has("relevant"):  # "relevant experience": years in the skill the role is about
            role = " " + re.sub(r"[^a-z]+", " ", (job.get("role") or "").lower()) + " "
            hit = sorted((k for k in ys if re.search(r"(^|[^a-z])" + re.escape(k) + r"([^a-z]|$)", role)), key=len, reverse=True)
        if hit:
            return str(ys[hit[0]])
        if has(" in ", " with ", " using ", " of ") and not re.search(r"\b(total|overall|professional)\b", l) and not re.search(r"years of (work |professional )?experience (do you have)?\s*\??\s*$", l.strip()):
            return None  # a specific skill not in your table: the AI checks the inventory (or leaves it for you)
        return str(P["years_experience"])
    if has("variable", "bonus", "incentive") and has("ctc", "salary", "compensation", "pay"):
        return "__leave__"  # variable pay isn't in your profile: left for you
    if has("expecting", "expected ctc", "expected salary") and kind in ("select", "radio", "combo", "listbtn") and not any(re.search(r"negotiable", o or "", re.I) for o in (options or [])):
        return "__leave__"  # fixed salary bands: left for you
    if has("current ctc", "current salary", "current compensation", "current annual", "present ctc", "last drawn", "current fixed"):
        if (extra or {}).get("inputType") == "number" or (extra or {}).get("kind") in ("select", "radio", "combo", "listbtn"):
            return str(P.get("current_ctc_lakhs", "")) if not has("inr", "rupees", " rs ", "per annum in") or has("lakh", "lpa", "lacs") else str(int(P.get("current_ctc_lakhs", 0)) * 100000)
        return P.get("current_ctc", "")
    if has("expected ctc", "expected salary", "salary expectation", "expected compensation", "desired salary", "desired pay", "expected annual", "expected fixed"):
        if (extra or {}).get("inputType") == "number":
            return ""
        if (extra or {}).get("kind") in ("select", "radio", "combo", "listbtn"):
            return "Negotiable"  # only picked if the list has such an option, otherwise left for you
        return P.get("expected_ctc", "")
    if has("current company", "current employer", "most recent employer", "present employer", "company name"): return P["current_company"]
    if has("current title", "current designation", "job title", "current role", "current position"): return P["current_title"]
    if has("country of residence", " country "): return P["country"]
    if has("relocat"):
        if kind in ("select", "radio", "combo", "listbtn") and any(re.search(r"based in|live in|reside", o or "", re.I) for o in (options or [])):
            jc = job_city(job).lower()
            same = jc in (P["city"].lower(), "gurgaon") or (P["city"].lower() in ("gurugram", "gurgaon") and jc in ("gurugram", "gurgaon"))
            return "Yes, I am based in " + job_city(job) if same else "Yes, I am open to relocating"
        return "Yes"
    if has("current location", "current city", " city ", " location ", "where are you based", "currently located", "where are you located",
           "currently residing", "where do you live", "preferred location"):
        return job_city(job)
    if has("relocat"): return "Yes"
    if has("willing to travel", "travel"): return "Yes"
    if has("sponsor"): return "No"
    if has("authorized to work", "authorised to work", "legally eligible", "work authorization", "right to work", "eligible to work"): return "Yes"
    if has("degree", "qualification", "education level", "highest education"): return P["degree"]
    if has("field of study", "major", "discipline", "specialization", "specialisation"): return P["field_of_study"]
    if has("graduat", "passing", "passed out") and has(" year", " when "): return P["graduation_year"]
    if has("certif", "do you have", "are you", "have you", "experience", "years") and not has("name of your", "which university", "which college"):
        pass   # "Do you have certifications: ... Pragmatic Institute ..." is not asking where you studied
    elif has("university", "college", "school", "institute"): return P["school"]
    if has("graduation year", "year of graduation", "passing year", "year of passing"): return P["graduation_year"]
    if has("pmp"): return "Yes"
    if has("how did you hear", "where did you hear", "how did you find", "how did you come to know"):
        return "LinkedIn" if "linkedin" in src else "Naukri" if "naukri" in src else "Company website"
    if has("currently employed", "presently employed", "are you employed"): return "No"
    if has("immediately", "immediate joiner", "join immediately"): return "Yes"
    if has("gender", "race", "ethnic", "veteran", "disability", "hispanic", "latino", "sexual orientation", "transgender"):
        return "__decline__"
    return None


STATES = {"andhra pradesh", "telangana", "karnataka", "tamil nadu", "kerala", "maharashtra", "gujarat", "rajasthan", "haryana",
          "punjab", "uttar pradesh", "delhi ncr", "west bengal", "odisha", "madhya pradesh", "bihar", "goa", "assam", "jharkhand",
          "chhattisgarh", "uttarakhand", "himachal pradesh", "india", "remote", "hybrid", "onsite", "on-site", "in office", "all areas"}


def job_city(job):
    """City the job is hiring for (first one listed); falls back to your own city."""
    loc = re.sub(r"\(.*?\)", " ", job.get("location") or "")
    for part in re.split(r"[,/|;]| - |\band\b", loc, flags=re.I):
        p_ = re.sub(r"^(hybrid|remote|onsite|on-site|in office)\s*[-:]?\s*", "", part.strip(), flags=re.I).strip(" .")
        if p_ and p_.lower() not in STATES and not re.fullmatch(r"\d+|\.+", p_):
            return {"gurgaon": "Gurugram", "bangalore": "Bengaluru", "new delhi": "New Delhi", "delhi": "New Delhi"}.get(p_.lower(), p_)
    return P["city"]


SOUTH = re.compile(r"bengaluru|bangalore|hyderabad|chennai|kochi|cochin|coimbatore|mysuru|mysore|mangaluru|mangalore|thiruvananthapuram|"
                   r"trivandrum|visakhapatnam|vizag|vijayawada|madurai|hubli|belgaum|belagavi|warangal|tirupati|kerala|karnataka|tamil|telangana|andhra", re.I)
NCR = re.compile(r"delhi|ncr|gurgaon|gurugram|noida|faridabad|ghaziabad", re.I)


def job_address(job):
    """Which saved address fits this job (None = use just 'India' when mandatory)."""
    where = (job.get("location") or "") + " " + job_city(job)
    if NCR.search(where):
        return P.get("addresses", {}).get("delhi")
    if SOUTH.search(where):
        return P.get("addresses", {}).get("bengaluru")
    return None


def pick_option(answer, options):
    """Map an answer onto one of the visible options."""
    if not options:
        return None
    opts = [o for o in options if o and not re.match(r"^(select|choose|--|please select)", o.strip(), re.I)]
    a = str(answer).strip().lower()
    if a == "__decline__":
        for o in opts:
            if re.search(r"decline|prefer not|don.?t wish|not to (say|disclose|answer)|rather not|choose not", o, re.I):
                return o
        return None
    for o in opts:
        if o.strip().lower() == a:
            return o
    if a in ("yes", "no"):
        for o in opts:
            if re.match(rf"^\s*{a}\b", o, re.I):
                return o
    lead = re.match(r"^(yes|no)\b", a)
    if lead:  # "Yes, I am open to relocating" among several "Yes, …" options: most shared words wins
        cands = [o for o in opts if re.match(rf"^\s*{lead.group(1)}\b", o, re.I)]
        words = set(re.findall(r"[a-z]{3,}", a)) - {"yes", "the", "and", "you", "are"}
        if cands:
            return max(cands, key=lambda o: len(words & set(re.findall(r"[a-z]{3,}", o.lower()))))
    if re.fullmatch(r"\d+", a):  # numeric answer onto ranges like "5-7 years"
        n = int(a)
        for o in opts:
            nums = [int(x) for x in re.findall(r"\d+", o)]
            if len(nums) >= 2 and nums[0] <= n <= nums[1]: return o
            if len(nums) == 1 and re.search(r"\+|more|above|over", o, re.I) and n >= nums[0]: return o
    if "immediate" in a:
        for o in opts:
            if re.search(r"immediate|0\s*(days|-)|15 days or less|less than 15", o, re.I):
                return o
    for o in opts:
        if a and (a in o.lower() or o.lower() in a):
            return o
    return None


# --------------------------------------------------------------------------------------------
# Browser work (all on one thread)
# --------------------------------------------------------------------------------------------
class Browser:
    def __init__(self):
        from playwright.sync_api import sync_playwright
        self.pw = sync_playwright().start()
        self.ctx = None
        self.jd_ctx = None
        self.watchers = []
        self.locked = set()

    def apply_ctx(self):
        if self.ctx:
            try:
                self.ctx.pages  # still alive?
                return self.ctx
            except Exception:
                self.ctx = None
        self.ctx = self.pw.chromium.launch_persistent_context(
            str(CHROME_PROFILE), channel="chrome", headless=False, no_viewport=True,
            args=["--disable-blink-features=AutomationControlled", "--start-maximized",
                  # keep pages working at full speed while the window is minimized (background post searches)
                  "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding", "--disable-background-timer-throttling"],
            ignore_default_args=["--enable-automation", "--disable-extensions", "--disable-component-extensions-with-background-pages"])
        self.ctx.on("close", lambda *_: setattr(self, "ctx", None))
        return self.ctx

    # ---------------- background work in the Job Agent window ----------------
    BLANK = ("about:blank", "chrome://newtab/", "chrome://new-tab-page/")

    def _window_state(self, page, state):
        """Minimize ("minimized") or restore ("normal") the Job Agent window that holds this page."""
        try:
            cdp = page.context.new_cdp_session(page)
            w = cdp.send("Browser.getWindowForTarget")
            if state == "normal":
                cdp.send("Browser.setWindowBounds", {"windowId": w["windowId"], "bounds": {"windowState": "normal"}})
            else:
                cdp.send("Browser.setWindowBounds", {"windowId": w["windowId"], "bounds": {"windowState": state}})
            cdp.detach()
        except Exception as e:
            log("window state:", e)

    @staticmethod
    def _front_pid():
        try:
            return int(subprocess.run(["osascript", "-e", 'tell application "System Events" to get unix id of first process whose frontmost is true'],
                                      capture_output=True, text=True, timeout=5).stdout.strip() or 0)
        except Exception:
            return 0

    @staticmethod
    def _refocus(pid):
        """Give focus back to the exact window/app you were using (works even when that is your own Chrome)."""
        if pid:
            try:
                subprocess.run(["osascript", "-e", f'tell application "System Events" to set frontmost of (first process whose unix id is {pid}) to true'],
                               capture_output=True, timeout=5)
            except Exception:
                pass

    def bg_hide(self, page, pid):
        """Keep the Job Agent window minimized and out of your way."""
        self._window_state(page, "minimized")
        self._refocus(pid)

    @staticmethod
    def _front_app():
        try:
            return subprocess.run(["osascript", "-e", 'tell application "System Events" to get name of first application process whose frontmost is true'],
                                  capture_output=True, text=True, timeout=5).stdout.strip()
        except Exception:
            return ""

    @staticmethod
    def _activate(app):
        if app:
            try:
                subprocess.run(["osascript", "-e", f'tell application "{app}" to activate'], capture_output=True, timeout=5)
            except Exception:
                pass

    def bg_page(self):
        """A tab for background work (post searches): reuses the window's blank start tab instead of adding another,
        keeps the window minimized when nothing else is going on in it, and gives focus back to the app you were using."""
        front = self._front_app()
        alive = False
        if self.ctx:
            try:
                self.ctx.pages
                alive = True
            except Exception:
                self.ctx = None
        ctx = self.apply_ctx()
        blanks = [p for p in ctx.pages if not p.is_closed() and (p.url or "about:blank") in self.BLANK]
        page = blanks[0] if blanks else ctx.new_page()
        others = [p for p in ctx.pages if p is not page and not p.is_closed() and (p.url or "about:blank") not in self.BLANK]
        if not others:
            self._window_state(page, "minimized")
        if front and "Chrome" not in front or not alive:
            self._activate(front)
        return page

    def bg_done(self, page, keep=False):
        """Finished: close the whole Job Agent window if this was the only thing in it, otherwise just this tab."""
        if keep:
            self._window_state(page, "normal")
            page.bring_to_front()
            return
        try:
            ctx = page.context
            others = [p for p in ctx.pages if p is not page and not p.is_closed() and (p.url or "about:blank") not in self.BLANK]
            busy = bool(self.watchers) or BATCH.get("running")
            if not others and not busy:
                ctx.close()
                self.ctx = None
            else:
                page.close()
        except Exception:
            try:
                page.close()
            except Exception:
                pass

    def gmail_schedule(self, msg_id, when, probe=False, to=""):
        """Opens a Gmail draft in the Job Agent window and schedules it with Gmail's own "Schedule send"
        (when = local time "YYYY-MM-DD HH:MM"). Gmail then sends it itself, even if the Mac is off."""
        page = self.bg_page()
        out = {"ok": False}
        shot = lambda n: page.screenshot(path=str(HOME / "logs" / f"gsched_{n}.png"))
        try:
            send = page.locator('div[role=dialog] [role=button][data-tooltip^="Send"], div[role=region] [role=button][data-tooltip^="Send"], [role=button][aria-label^="Send"]').first
            opened = False
            if msg_id:
                page.goto(f"https://mail.google.com/mail/u/0/#drafts?compose={msg_id}", wait_until="domcontentloaded", timeout=60000)
                try:
                    send.wait_for(state="visible", timeout=25000)
                    opened = True
                except Exception:
                    pass
            if not opened and to:
                # the way you'd do it: search your drafts for this recipient and open the newest one
                from urllib.parse import quote
                page.goto("https://mail.google.com/mail/u/0/#search/" + quote(f"in:draft to:{to}"), wait_until="domcontentloaded", timeout=60000)
                row = page.locator('div[role=main] tr.zA').first
                row.wait_for(state="visible", timeout=30000)
                row.click()
                send.wait_for(state="visible", timeout=30000)
                opened = True
            if not opened:
                raise RuntimeError("couldn't open the draft in Gmail")
            page.wait_for_timeout(1500)
            if probe:
                shot("1")
                out["buttons"] = page.evaluate("""() => [...document.querySelectorAll('[role=button],[role=menuitem],button')].filter(e => e.offsetParent)
                   .map(e => ({ aria: e.getAttribute('aria-label'), tip: e.getAttribute('data-tooltip'), text: (e.innerText || '').trim().slice(0, 40) }))
                   .filter(x => /send|schedul/i.test((x.aria || '') + (x.tip || '') + x.text))""")
            more = page.locator('[role=button][aria-label="More send options"], [role=button][data-tooltip="More send options"]').first
            more.click(timeout=15000)
            page.wait_for_timeout(800)
            page.locator('[role=menuitem]:has-text("Schedule send")').first.click(timeout=15000)
            page.wait_for_timeout(1200)
            if probe:
                shot("2")
                out["dialog"] = page.evaluate("""() => [...document.querySelectorAll('[role=dialog], [role=alertdialog]')].filter(e => e.offsetParent).map(d => d.innerText.slice(0, 500))""")
            page.locator('[role=menuitem]:has-text("Pick date"), [role=button]:has-text("Pick date"), div:text-is("Pick date & time")').first.click(timeout=15000)
            page.wait_for_timeout(1200)
            d, t = when.split(" ")
            y, m, dd = (int(x) for x in d.split("-"))
            hh, mm = (int(x) for x in t.split(":"))
            date_txt = time.strftime("%b %-d, %Y", (y, m, dd, 0, 0, 0, 0, 0, -1))
            time_txt = time.strftime("%-I:%M %p", (y, m, dd, hh, mm, 0, 0, 0, -1))
            if probe:
                shot("3")
                out["inputs"] = page.evaluate("""() => [...document.querySelectorAll('input')].filter(e => e.offsetParent).map(e => ({ aria: e.getAttribute('aria-label'), value: e.value, type: e.type }))""")
            di = page.locator('input[aria-label="Date"]').first
            ti = page.locator('input[aria-label="Time"]').first
            di.click(); di.fill(date_txt); di.press("Tab")
            ti.click(); ti.fill(time_txt); ti.press("Tab")
            page.wait_for_timeout(600)
            if probe:
                shot("4")
            btn = page.locator('[role=dialog] [role=button]:has-text("Schedule send"), [role=dialog] button:has-text("Schedule send")').last
            btn.click(timeout=15000)
            page.wait_for_timeout(3000)
            body = page.evaluate("() => document.body.innerText.slice(0, 4000)")
            out["ok"] = bool(re.search(r"Send scheduled|scheduled for", body, re.I))
            if not out["ok"]:
                shot("fail")
                out["error"] = "Gmail didn't confirm the schedule"
            out["when"] = f"{date_txt} {time_txt}"
        except Exception as e:
            try:
                shot("fail")
            except Exception:
                pass
            out["error"] = str(e)[:200]
        finally:
            self.bg_done(page)
        return out

    def jd_context(self):
        if not self.jd_ctx:
            self.jd_ctx = self.pw.chromium.launch_persistent_context(
                str(JD_PROFILE), channel="chrome", headless=True, user_agent=CONF.get("user_agent",
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"),
                args=["--disable-blink-features=AutomationControlled"], ignore_default_args=["--enable-automation"])
        return self.jd_ctx

    # ---------------- JD fetch ----------------
    def fetch_jd(self, url):
        if "naukri.com" not in url:
            return self.fetch_any(url)
        page = self.jd_context().new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(3500)
            data = page.evaluate("""() => {
              const t = s => { const e = document.querySelector(s); return e ? e.innerText.trim() : ''; };
              const pick = (...ss) => { for (const s of ss) { const v = t(s); if (v) return v; } return ''; };
              let ld = {};
              for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
                try { const j = JSON.parse(s.textContent); if (j['@type'] === 'JobPosting') ld = j; } catch (e) {} }
              const desc = pick('section[class*="job-desc-container"]', '[class*="JDC__dang-inner-html"]', '[class*="job-desc"]') ||
                           (ld.description || '').replace(/<[^>]+>/g, ' ');
              const loc = pick('[class*="jhc__location"]', '[class*="jhc__loc"]') ||
                          (((ld.jobLocation || [])[0] || ld.jobLocation || {}).address || {}).addressLocality || '';
              const external = [...document.querySelectorAll('button, a')].some(b => /apply on company (site|website)/i.test(b.innerText || ''));
              const org = (ld.hiringOrganization || {}).name || '';
              return { title: ld.title || pick('h1'), company: org || pick('[class*="jd-header-comp-name"] a'), location: loc, text: desc, external,
                       blocked: /access denied|captcha/i.test(document.title) };
            }""")
            data["text"] = re.sub(r"\n{3,}", "\n\n", data.get("text") or "")[:8000]
            data["ok"] = bool(data["text"]) and not data.get("blocked")
            return data
        finally:
            page.close()

    def fetch_search(self, url):
        """Reads a Naukri search results page (headless) and returns the job cards."""
        page = self.jd_context().new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(5000)
            jobs = page.evaluate("""() => [...document.querySelectorAll('.srp-jobtuple-wrapper, article.jobTuple')].map(c => {
                const a = c.querySelector('a.title'); const t = s => { const e = c.querySelector(s); return e ? e.innerText.trim() : ''; };
                return a ? { title: a.innerText.trim(), url: a.href.split('?')[0], company: t('.comp-name'), location: t('.locWdth') || t('.loc-wrap'),
                             exp: t('.exp-wrap') || t('.expwdth') } : null; }).filter(Boolean).slice(0, 40)""")
            if not jobs and "naukrigulf.com" in url:   # Naukrigulf cards: title / company / "3 - 5 Years<location>" lines
                jobs = page.evaluate(r"""() => [...document.querySelectorAll('.srp-tuple')].map(c => {
                    const a = c.querySelector('a.info-position') || c.querySelector('a[href*="-jid-"]'); if (!a) return null;
                    const lines = (c.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
                    const ex = lines.find(l => /\d+\s*-\s*\d+\s*Years?/i.test(l)) || '';
                    return { title: lines[0] || '', url: a.href.split('?')[0], company: lines[1] || '',
                             location: ex.replace(/^.*?Years?/i, '').trim(), exp: (ex.match(/\d+\s*-\s*\d+\s*Years?/i) || [''])[0] }; })
                  .filter(Boolean).slice(0, 40)""")
            return {"ok": True, "jobs": jobs}
        finally:
            page.close()

    def fetch_any(self, url):
        """Reads any job page (Workday, company sites, LinkedIn) with a real browser."""
        page = self.jd_context().new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(5000)
            data = page.evaluate("""() => {
              const t = s => { const e = document.querySelector(s); return e ? e.innerText.trim() : ''; };
              const pick = (...ss) => { for (const s of ss) { const v = t(s); if (v) return v; } return ''; };
              let ld = {};
              for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
                try { const j = JSON.parse(s.textContent); const a = Array.isArray(j) ? j : [j];
                      for (const x of a) if (x && x['@type'] === 'JobPosting') ld = x; } catch (e) {} }
              const meta = n => (document.querySelector(`meta[property="${n}"], meta[name="${n}"]`) || {}).content || '';
              // take the longest candidate block (short "description" snippets are often just meta text)
              const cands = ['[data-automation-id="jobPostingDescription"]', '.show-more-less-html__markup', '#content .job__description',
                '[class*="job-description"]', '[class*="jobDescription"]', '[class*="description"]', '[class*="Description"]', 'main', 'article', '[role=main]']
                .flatMap(sel => [...document.querySelectorAll(sel)]).map(e => (e.innerText || '').trim());
              cands.push((ld.description || '').replace(/<[^>]+>/g, ' '));
              let desc = cands.sort((a, b) => b.length - a.length)[0] || '';
              if (desc.length < 300) desc = (document.body.innerText || '').trim();
              const loc = pick('[data-automation-id="locations"]', '[class*="location"]') ||
                          ((((ld.jobLocation || [])[0] || ld.jobLocation || {}).address || {}).addressLocality || '');
              return { title: ld.title || pick('[data-automation-id="jobPostingHeader"]', 'h1') || document.title,
                       company: (ld.hiringOrganization || {}).name || meta('og:site_name') || location.hostname.split('.').slice(-3, -2)[0] || '',
                       location: loc, text: desc, blocked: /access denied|captcha|just a moment/i.test(document.title) };
            }""")
            data["text"] = re.sub(r"\n{3,}", "\n\n", data.get("text") or "")[:8000]
            data["location"] = re.sub(r"^locations?\s*", "", data.get("location") or "", flags=re.I).strip()
            data["ok"] = len(data["text"]) > 200 and not data.get("blocked")
            data["url"] = page.url
            return data
        finally:
            page.close()

    # ---------------- form filling ----------------
    def collect(self, frame, root=None):
        try:
            return frame.evaluate(COLLECT_JS, root)
        except Exception as e:
            log("collect failed:", e)
            return []

    def best_frame(self, page):
        best, score = page.main_frame, -1
        for f in page.frames:
            try:
                n = f.evaluate("() => document.querySelectorAll('input:not([type=hidden]), textarea, select').length")
            except Exception:
                continue
            if n > score:
                best, score = f, n
        return best

    def fill(self, frame, job, pdf, root=None, ask_ai=True):
        progress(job.get("id"), "fill", "Filling the form with your details")
        """Fill empty fields one at a time, re-reading the form after each change (React forms re-render).
        Returns (filled_count, unanswered_labels)."""
        key = lambda f: f["kind"] + "|" + (f.get("label") or "") + "|" + (f.get("name") or "")
        attempted, pending, unanswered, filled = set(), [], [], 0
        files_total = None
        for _ in range(80):
            fields = self.collect(frame, root)
            if files_total is None:
                files_total = len([x for x in fields if x["kind"] == "file" and not re.search(r"autofill|auto-fill", x.get("label", ""), re.I)])
            todo = [f for f in fields if key(f) not in attempted and not f.get("value")]
            if not todo:
                break
            f = todo[0]
            attempted.add(key(f))
            label = (f.get("label") or "").strip()
            try:
                if f["kind"] == "file":
                    lbl = (label + " " + f.get("name", "")).lower()
                    if pdf is None or re.search(r"naukri\.com", frame.page.url):
                        continue  # never upload on Naukri: it would replace the resume on your Naukri profile
                    if job.get("_cover") and re.search(r"cover", lbl):  # a cover letter was sent with this application
                        if f.get("gform"):
                            if self.gform_upload(frame, f, job["_cover"]):
                                filled += 1
                        else:
                            self.el(frame, f).set_input_files(str(job["_cover"]))
                            filled += 1
                        continue
                    if re.search(r"cover|letter|transcript|portfolio|photo|certificate|autofill|auto-fill|parse|profile picture|avatar", lbl):
                        continue
                    if re.search(r"\b(resume|cv|curriculum)\b|résumé", lbl) or files_total == 1:
                        if f.get("gform"):
                            if self.gform_upload(frame, f, pdf):
                                filled += 1
                            continue
                        self.el(frame, f).set_input_files(str(pdf))
                        filled += 1
                        frame.page.wait_for_timeout(1500)
                    continue
                if f["kind"] == "checkbox":
                    if f.get("aria") and re.search(r"^record .*as the email", label, re.I):
                        self.el(frame, f).click(timeout=3000)  # Google Forms: "Record <your email> as the email…"
                        filled += 1
                    continue  # consent/terms boxes stay for you to tick consciously
                if re.search(r"leave (this )?(field )?(blank|empty)|do not (fill|complete)|honeypot", label, re.I):
                    continue  # spam trap: must stay empty
                if not f.get("required"):
                    continue  # optional fields are left blank on purpose
                if f["kind"] in ("combo", "listbtn") and not f.get("options"):
                    f["options"] = self.combo_options(frame, f)
                ans = rule_answer(label, f["kind"], f.get("options"), job, f)
                if ans == "__leave__":
                    continue  # yours to answer: listed for you at the end, never guessed by the AI
                if ans in (None, ""):
                    if label and (f.get("required") or f["kind"] in ("radio", "select", "textarea", "combo", "listbtn") or "?" in label):
                        pending.append(f)
                    continue
                if self.try_set(frame, f, ans, root):
                    filled += 1
                    self.locked.add((f["kind"], f.get("label"), f.get("name")))  # profile fact: reviewer may not change it
            except Exception as e:
                log("field error:", label[:60], str(e).split("\n")[0][:120])

        if pending and ask_ai:
            answers = self.ask_ai(pending, job)
            for i, f in enumerate(pending):
                a = answers.get(i, "")
                ok = False
                if a:
                    ok = self.try_set(frame, f, a, root)
                if ok:
                    filled += 1
        # What's still empty and needs you: required fields, plus questions I had no verified answer for
        final = self.collect(frame, root)
        asked = {key(f) for f in pending}
        for f in final:
            if f.get("value") or f["kind"] == "file" and not f.get("required"):
                continue
            if f.get("required") or key(f) in asked:
                lab = (f.get("label") or f.get("question") or "").strip()
                if f["kind"] == "checkbox":
                    lab = "Tick: " + lab
                unanswered.append(lab)
        return filled, [u for u in dict.fromkeys(unanswered) if u]

    def try_set(self, frame, f, ans, root=None):
        for attempt in range(2):
            try:
                if attempt:
                    frame.page.wait_for_timeout(800)
                    k = (f["kind"], f.get("label"), f.get("name"))
                    cur = next((x for x in self.collect(frame, root) if (x["kind"], x.get("label"), x.get("name")) == k), None)
                    if not cur:
                        return False
                    if cur.get("value"):
                        return True
                    cur["options"] = f.get("options") or cur.get("options")
                    f = cur
                return self.set_value(frame, f, ans)
            except Exception as e:
                log("retrying field:", (f.get("label") or "")[:50], str(e).split("\n")[0][:80])
        return False

    def el(self, frame, f):
        return frame.locator(f'[data-ja-idx="{f["idx"]}"]').first

    def fresh(self, frame, f, root=None):
        """React forms re-render after menus close; re-read the form and return the same field's current locator."""
        k = lambda x: (x["kind"], x.get("label"), x.get("name"))
        for x in self.collect(frame, root):
            if k(x) == k(f):
                return self.el(frame, x)
        return self.el(frame, f)

    def visible_options(self, frame):
        return frame.evaluate("""() => [...document.querySelectorAll('[role=option], [class*="option"][id*="option"], .dropdown-results li, li[class*="result"]')]
            .filter(o => { const r = o.getBoundingClientRect(); return r.width > 0 && r.height > 0; })
            .map(o => (o.innerText || '').trim()).filter(Boolean).slice(0, 80)""")

    def combo_options(self, frame, f):
        try:
            self.close_menus(frame)
            el = self.fresh(frame, f)
            try:
                el.scroll_into_view_if_needed(timeout=2000)
                el.click(timeout=2500)
            except Exception:
                el.focus(timeout=2000)
                frame.page.keyboard.press("ArrowDown")
            frame.page.wait_for_timeout(700)
            opts = self.visible_options(frame)
            el.press("Escape")
            frame.page.wait_for_timeout(200)
            return opts
        except Exception:
            return []

    def set_combo(self, frame, f, ans):
        opts = f.get("options") or []
        target = pick_option(ans, opts) if opts else None
        if opts and not target and ans != "__free__":
            # options are a fixed list and none fits -> only free-typing places (city etc.) continue
            if not re.search(r"location|city|country|state|school|university|college", f.get("label", ""), re.I):
                return False
        text = target or str(ans)
        if text == "__decline__":
            return False
        self.close_menus(frame)
        el = self.fresh(frame, f)
        try:
            el.scroll_into_view_if_needed(timeout=2000)
            el.click(timeout=2500)
        except Exception:
            el.focus(timeout=2000)  # covered by another menu: focus it directly
        try:
            el.fill("", timeout=2000)
        except Exception:
            pass
        frame.page.keyboard.type(text[:40], delay=35)
        frame.page.wait_for_timeout(1200)
        if "workday" in frame.page.url:
            frame.page.keyboard.press("Enter")  # Workday prompts search on Enter
            frame.page.wait_for_timeout(1200)
        cands = frame.locator('[role=option], [data-automation-id="promptOption"], .dropdown-results li, li[class*="result"]')
        best = None
        for i in range(min(cands.count(), 30)):
            c = cands.nth(i)
            try:
                if not c.is_visible():
                    continue
                t = (c.inner_text() or "").strip()
            except Exception:
                continue
            if t.lower() == text.lower():
                best = c
                break
            if best is None and text.lower() in t.lower():
                best = c
        if best is None and cands.count() and re.search(r"location|city", f.get("label", ""), re.I):
            best = cands.first
        clicked = False
        if best is not None:
            try:
                best.click(timeout=1500)
                clicked = True
            except Exception:
                pass
        if not clicked:
            frame.page.keyboard.press("Enter")  # menus highlight the first matching option
        frame.page.wait_for_timeout(500)
        self.close_menus(frame)
        return True

    def set_listbtn(self, frame, f, ans):
        """Workday-style dropdown button: open, read options, click the matching one."""
        self.close_menus(frame)
        el = self.fresh(frame, f)
        el.scroll_into_view_if_needed(timeout=2000)
        el.click(timeout=3000)
        frame.page.wait_for_timeout(800)
        opts = self.visible_options(frame)
        target = pick_option(ans, opts)
        if not target:
            self.close_menus(frame)
            return False
        opt = frame.locator('[role=option]').filter(has_text=target)
        for i in range(min(opt.count(), 10)):
            o = opt.nth(i)
            if o.is_visible() and (o.inner_text() or "").strip() == target:
                o.click(timeout=3000)
                frame.page.wait_for_timeout(400)
                return True
        if opt.count():
            opt.first.click(timeout=3000)
            return True
        self.close_menus(frame)
        return False

    def gform_upload(self, frame, f, pdf):
        """Google Forms file question: Add file -> Google Picker -> Browse -> your PDF (uploads to your Drive, as Forms requires)."""
        page = frame.page
        name = Path(str(pdf)).name
        item_has_file = lambda: frame.evaluate("(i) => { const b = document.querySelector(`[data-ja-idx=\"${i}\"]`); const it = b && b.closest('[role=listitem]'); return !!it && /\\.(pdf|docx?)\\b/i.test(it.innerText || ''); }", f["idx"])
        progress((getattr(self, "cur_job", None) or {}).get("id"), "fill", f"Attaching {name}")
        btn = self.el(frame, f)
        btn.scroll_into_view_if_needed(timeout=3000)
        btn.click(timeout=4000)
        picker = None
        for _ in range(30):
            page.wait_for_timeout(500)
            picker = next((fr for fr in page.frames if "picker" in (fr.url or "")), None)
            if picker:
                break
        if not picker:
            log("gform upload: picker didn't open")
            return False
        page.wait_for_timeout(2500)
        try:
            tab = picker.get_by_role("tab", name=re.compile(r"upload", re.I))
            if tab.count():
                tab.first.click(timeout=3000)
                page.wait_for_timeout(1000)
        except Exception:
            pass
        browse = picker.get_by_role("button", name=re.compile(r"browse", re.I))
        if not browse.count():
            browse = picker.get_by_text(re.compile(r"^\s*browse\s*$", re.I))
        try:
            with page.expect_file_chooser(timeout=15000) as fc:
                browse.first.click(timeout=8000)
            fc.value.set_files(str(pdf))
        except Exception as e:
            log("gform upload: browse failed:", str(e).split("\n")[0][:120])
            return False
        for i in range(60):
            page.wait_for_timeout(1000)
            try:
                if item_has_file():
                    log("gform upload: attached", name)
                    return True
            except Exception:
                pass
            if i in (8, 20, 40):  # some pickers wait for an explicit Upload / Insert
                for nm in ("Upload", "Insert", "Select"):
                    try:
                        b = picker.get_by_role("button", name=re.compile(rf"^\s*{nm}\s*$", re.I))
                        if b.count() and b.first.is_visible():
                            b.first.click(timeout=2000)
                    except Exception:
                        pass
        log("gform upload: no file chip after 60s")
        return False

    def gform_clear_files(self, frame, cover=False):
        """Google Forms: remove already-attached resume/CV files (cover letters are left alone)."""
        removed = 0
        for _ in range(3):
            btns = frame.locator('[role=listitem] [role=button][aria-label*="Remove" i], [role=listitem] [aria-label^="Remove" i]')
            hit = None
            for i in range(btns.count()):
                b = btns.nth(i)
                try:
                    item = b.evaluate("e => { let it = e.closest('[role=listitem]'); while (it && !it.querySelector('[role=heading]')) it = it.parentElement && it.parentElement.closest('[role=listitem]'); return it ? it.innerText : ''; }")
                except Exception:
                    continue
                first = item.split("\n")[0]
                if (re.search(r"cover", first, re.I) if cover else (re.search(r"\b(resume|cv|curriculum)\b|résumé", first, re.I) and not re.search(r"cover", first, re.I))):
                    hit = b
                    break
            if not hit:
                break
            hit.click(timeout=3000)
            frame.page.wait_for_timeout(1500)
            removed += 1
        log("gform: removed", removed, "attached file(s)")
        return removed

    def close_menus(self, frame):
        try:
            frame.page.keyboard.press("Escape")
            frame.page.wait_for_timeout(150)
        except Exception:
            pass

    def set_value(self, frame, f, ans):
        kind = f["kind"]
        if kind == "radio":
            opt = pick_option(ans, f.get("options"))
            if not opt:
                return False
            el = frame.locator(f'[data-ja-idx="{f["optionIdx"][f["options"].index(opt)]}"]').first
            try:
                el.scroll_into_view_if_needed(timeout=2000)
                el.check(timeout=3000)
            except Exception:
                try:
                    el.evaluate("e => { const l = e.id && document.querySelector(`label[for=\"${CSS.escape(e.id)}\"]`); (l || e).scrollIntoView({block: 'center'}); (l || e).click(); }")
                except Exception:
                    el.check(force=True, timeout=3000)
            return True
        if kind == "select":
            opt = pick_option(ans, f.get("options"))
            if not opt:
                return False
            self.el(frame, f).select_option(label=opt, timeout=4000)
            return True
        if kind == "listbtn":
            return self.set_listbtn(frame, f, ans)
        if kind == "combo" or (f.get("autocomplete") == "off" and re.search(r"location|city", f.get("label", ""), re.I)):
            return self.set_combo(frame, f, ans)
        if ans == "__decline__":
            return False
        if f.get("inputType") == "number":
            m = re.search(r"\d+(\.\d+)?", str(ans))
            if not m:
                return False
            ans = m.group(0)
        val = str(ans)[: f["maxLength"]] if f.get("maxLength") else str(ans)
        self.el(frame, f).fill(val, timeout=4000)
        return True

    def ask_ai(self, pending, job):
        qs = [{"label": f.get("label", ""), "type": ("select" if f["kind"] in ("combo", "listbtn") and f.get("options") else f["kind"]),
               "options": f.get("options") or [], "required": bool(f.get("required"))} for f in pending]
        try:
            r = post_n8n("hunt-answer", {"questions": qs, "company": job.get("company"), "role": job.get("role"),
                                         "jd": job.get("jd", ""), "profile": {k: v for k, v in P.items() if not k.startswith("_")}}, timeout=90)
            return {int(a["i"]): a.get("answer", "") for a in r.get("answers", []) if str(a.get("answer", "")).strip()}
        except Exception as e:
            log("AI answers unavailable:", e)
            return {}

    def click_text(self, page_or_frame, pattern, roles=("button", "link")):
        for role in roles:
            loc = page_or_frame.get_by_role(role, name=re.compile(pattern, re.I))
            for i in range(min(loc.count(), 5)):
                el = loc.nth(i)
                try:
                    name = (el.inner_text(timeout=1000) or el.get_attribute("aria-label") or "").strip()
                except Exception:
                    name = ""
                if FORBIDDEN.search(name):
                    continue
                if el.is_visible():
                    el.click(timeout=5000)
                    return True
        return False

    # ---------------- second AI: reviews the filled form and corrects it ----------------
    SENSITIVE = re.compile(r"consent|agree|terms|privacy|declar|acknowledg|gender|race|ethnic|veteran|disab|sexual|religio|caste|"
                           r"salary|ctc|compensation|pay\b|date of birth|\bdob\b|pan\b|aadhaar|passport|social security", re.I)

    def review_form(self, frame, job, root=None, rounds=2):
        progress(job.get("id"), "fill", "A second AI is checking every answer on the form")
        """Sends every filled field to the reviewer agent, applies its corrections, repeats until it approves."""
        notes, summary = [], ""
        for rnd in range(rounds):
            fields = [f for f in self.collect(frame, root) if f["kind"] != "file"]
            if not fields:
                break
            changeable = [f for f in fields if f["kind"] != "checkbox" and not self.SENSITIVE.search(f.get("label") or "")
                          and (f.get("required") or f.get("value")) and (f["kind"], f.get("label"), f.get("name")) not in self.locked]
            if not changeable:
                log("form review skipped: every answer on this page came from your profile")
                if rnd == 0:
                    summary = "all answers from your saved profile"
                break
            payload = [{"i": i, "label": (f.get("label") or f.get("question") or "")[:250],
                        "type": "choice" if f["kind"] in ("combo", "listbtn", "radio", "select") else f["kind"],
                        "options": f.get("options") or [], "required": bool(f.get("required")), "value": f.get("value", "")}
                       for i, f in enumerate(fields)]
            try:
                r = post_n8n("hunt-review-form", {"fields": payload, "page": frame.page.url,
                             "job": {"company": job.get("company"), "role": job.get("role"), "jd": job.get("jd", ""), "city": job_city(job)},
                             "profile": {k: v for k, v in P.items() if not k.startswith("_")}}, timeout=150)
            except Exception as e:
                log("form reviewer unavailable:", e)
                break
            notes += r.get("notes") or []
            summary = r.get("summary") or summary
            fixes = r.get("fixes") or []
            if r.get("verdict") == "approve" or not fixes:
                log(f"form reviewer approved (round {rnd + 1})")
                break
            applied = 0
            key = lambda x: (x["kind"], x.get("label"), x.get("name"))
            for fx in fixes:
                i = fx.get("i")
                if not isinstance(i, int) or i >= len(fields):
                    continue
                f = fields[i]
                label = f.get("label") or ""
                if f["kind"] == "checkbox" or self.SENSITIVE.search(label):
                    continue  # consent / diversity / salary / ID stay yours
                if not f.get("required") and not f.get("value"):
                    continue  # optional blanks stay blank
                if (f["kind"], f.get("label"), f.get("name")) in self.locked:
                    continue  # answers taken from your profile are fixed facts
                val = str(fx.get("value", ""))
                cur = next((x for x in self.collect(frame, root) if key(x) == key(f)), None)
                if not cur:
                    continue
                try:
                    if val == "" and cur["kind"] in ("text", "textarea"):
                        self.el(frame, cur).fill("")
                        applied += 1
                    elif val and self.set_value(frame, dict(cur, options=f.get("options") or cur.get("options")), val):
                        applied += 1
                        log(f"reviewer fixed '{label[:50]}' -> '{val[:40]}' ({fx.get('why', '')[:60]})")
                except Exception as e:
                    log("reviewer fix failed:", label[:50], str(e).split("\n")[0][:80])
            if not applied:
                break
        return [n for n in dict.fromkeys(notes) if n], summary

    def still_needed(self, frame, root=None):
        out = []
        for f in self.collect(frame, root):
            if f.get("required") and not f.get("value"):
                out.append(("Tick: " if f["kind"] == "checkbox" else "") + (f.get("label") or f.get("question") or "A required field").strip())
        return list(dict.fromkeys(out))

    # ---------------- Workday ----------------
    def wd_click(self, page, autom, timeout=4000):
        loc = page.locator(f'[data-automation-id="{autom}"]').first
        if loc.count() and loc.is_visible():
            loc.click(timeout=timeout)
            return True
        return False

    def wd_next_button(self, page):
        for autom in ("bottom-navigation-next-button", "pageFooterNextButton", "wd-CommandButton_next"):
            b = page.locator(f'[data-automation-id="{autom}"]').first
            if b.count() and b.is_visible():
                return b
        return None

    def wd_signin(self, page, job=None):
        """Signs in with this company's Keychain password, or prepares a new account. Returns a note when you're needed."""
        from urllib.parse import urlparse
        host = urlparse(page.url).hostname or ""
        company = (job or {}).get("company") or host.split(".")[0]
        email = page.locator('[data-automation-id="email"]').first
        if not (email.count() and email.is_visible()):
            if not self.wd_click(page, "utilityButtonSignIn") and not self.click_text(page, r"^\s*sign in\s*$"):
                return None
            page.wait_for_timeout(2500)
            email = page.locator('[data-automation-id="email"]').first
            if not email.count():
                return None
        pw = workday_password(host)
        if pw:
            if page.locator('[data-automation-id="verifyPassword"]').first.is_visible():
                self.wd_click(page, "signInLink")  # opened on Create Account: try signing in first
                page.wait_for_timeout(2000)
            page.locator('[data-automation-id="email"]').first.fill(P["email"])
            page.locator('[data-automation-id="password"]').first.fill(pw)
            if not self.wd_click(page, "signInSubmitButton"):
                page.locator('[data-automation-id="click_filter"]').first.click(timeout=3000)
            page.wait_for_timeout(4000)
            err = page.locator('[data-automation-id="errorMessage"], [role=alert]')
            if not (err.count() and err.first.is_visible()):
                return None
            if workday_password(host) == pw and _security("find-internet-password", "-s", host, "-a", P["email"])[0] == 0:
                return (f"Your saved password for {company}'s Workday didn't work. Sign in yourself (or use Forgot Password); "
                        "I'll fill each page after that.")
        # No account with this company yet: make a strong password, save it in Keychain first, fill Create Account
        if not page.locator('[data-automation-id="verifyPassword"]').first.is_visible():
            self.wd_click(page, "createAccountLink")
            page.wait_for_timeout(2000)
        newpw = new_workday_password(host, company)
        for autom, val in (("email", P["email"]), ("password", newpw), ("verifyPassword", newpw)):
            f = page.locator(f'[data-automation-id="{autom}"]').first
            if f.count():
                f.fill(val)
        return (f"You don't have a Workday account with {company} yet. I created a strong password, saved it in your Mac Keychain "
                f"(\"Workday - {company}\") and filled the Create Account form. Tick the terms box and click Create Account. "
                "If the Passwords extension offers to save it, click Save so it's in the Passwords app too. "
                "Verify your email if asked; I'll fill each page after that.")

    def workday(self, page, job, pdf):
        progress(job.get("id"), "open", "Opening Workday and signing you in")
        page.goto(job["url"], wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(4000)
        if not self.wd_click(page, "adventureButton") and not self.click_text(page, r"^\s*apply\s*$"):
            return "problem", "I couldn't find the Apply button on this Workday page (the job may be closed).", []
        page.wait_for_timeout(2500)
        # Prefer "Autofill with Resume" so Workday pre-fills experience from the tailored PDF
        if not self.wd_click(page, "autofillWithResume"):
            self.wd_click(page, "applyManually")
        page.wait_for_timeout(3000)
        note = self.wd_signin(page, job)
        if note:
            return "ready", note, []
        page.wait_for_timeout(3000)
        all_un = []
        for step in range(10):
            page.wait_for_timeout(2500)
            frame = page.main_frame
            heading = ""
            try:
                heading = (page.locator('[data-automation-id="progressBarActiveStep"], h2').first.inner_text(timeout=2000) or "").strip()
            except Exception:
                pass
            _, un = self.fill(frame, job, pdf)
            self.review_form(frame, job, rounds=2)
            un = self.still_needed(frame)
            all_un = un  # only the current page's gaps matter
            nxt = self.wd_next_button(page)
            label = (nxt.inner_text() or "").strip() if nxt else ""
            if not nxt or FORBIDDEN.search(label) or re.search(r"review", heading, re.I):
                return "ready", f"Workday is on its final page ({heading or 'Review'}). Check everything, then click Submit yourself.", all_un
            if un:
                return "ready", f"Workday page \"{heading or 'current step'}\" needs a few answers from you. Fill them and click Save and Continue; I'll fill each next page.", un
            nxt.click(timeout=5000)
            page.wait_for_timeout(3000)
            errs = page.locator('[data-automation-id="errorMessage"]')
            if errs.count() and errs.first.is_visible():
                return "ready", f"Workday flagged something on \"{heading or 'this page'}\". Fix the highlighted fields and click Save and Continue; I'll keep going after that.", all_un
        return "ready", "I filled the Workday pages I could. Check the window and continue from there.", all_un

    def debug_page(self, url, dump=False):
        """Diagnostics only: records how a job page / Easy Apply dialog is built. Never submits; closes the tab."""
        page = self.apply_ctx().new_page()
        out = {"url": url}
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(5000)
            if dump:  # field dump of any form page: what the filler sees
                out["final_url"] = page.url
                out["text"] = page.evaluate("() => document.body ? document.body.innerText.slice(0, 6000) : ''")
                page.screenshot(path=str(HOME / "logs" / "debug_page.png"), full_page=True)
                out["fields"] = [{k: f.get(k) for k in ("kind", "label", "required", "options", "value", "name")} for f in self.collect(self.best_frame(page))]
                out["file_items"] = page.evaluate("""() => [...document.querySelectorAll('[role=listitem]')].filter(it => /add file|\\.pdf/i.test(it.innerText)).map(it => ({ text: it.innerText.slice(0, 200), btns: [...it.querySelectorAll('[role=button], button, [aria-label], [data-tooltip]')].map(b => ({ tag: b.tagName, role: b.getAttribute('role'), aria: b.getAttribute('aria-label'), tip: b.getAttribute('data-tooltip'), text: (b.innerText || '').trim().slice(0, 40) })).slice(0, 15) }))""")
                out["roles"] = page.evaluate("""() => [...document.querySelectorAll('[role=radio],[role=checkbox],[role=listbox],[role=option],[role=heading],input,textarea')].slice(0, 80).map(e => ({ tag: e.tagName, role: e.getAttribute('role'), type: e.type || '', aria: (e.getAttribute('aria-label') || '').slice(0, 80), lb: e.getAttribute('aria-labelledby'), req: e.getAttribute('aria-required'), dv: (e.getAttribute('data-value') || '').slice(0, 40), text: (e.innerText || '').trim().slice(0, 80), hidden: !e.offsetParent }))""")
                return out
            probe = """() => {
              const info = e => ({ tag: e.tagName, text: (e.innerText || '').trim().slice(0, 60), aria: e.getAttribute('aria-label'),
                cls: String(e.className || '').slice(0, 80), data: [...e.attributes].filter(a => a.name.startsWith('data-')).map(a => a.name).slice(0, 6), href: (e.href || '').slice(0, 90) });
              const roots = [document];
              const walk = r => { for (const el of r.querySelectorAll('*')) if (el.shadowRoot) { roots.push(el.shadowRoot); walk(el.shadowRoot); } };
              walk(document);
              const pick = (sel, re) => roots.flatMap(r => [...r.querySelectorAll(sel)]).filter(e => !re || re.test((e.innerText || '') + ' ' + (e.getAttribute('aria-label') || ''))).slice(0, 15).map(info);
              return { shadowRoots: roots.length - 1,
                applyish: pick('button, a', /apply/i),
                dialogs: pick('[role=dialog], [data-test-modal], .artdeco-modal, [data-test-modal-id]'),
                dialogButtons: roots.flatMap(r => [...r.querySelectorAll('[role=dialog] button, .artdeco-modal button, [data-test-modal] button')]).slice(0, 20).map(info),
                inputs: roots.reduce((n, r) => n + r.querySelectorAll('input, select, textarea').length, 0),
                iframes: [...document.querySelectorAll('iframe')].map(f => (f.src || '').slice(0, 100)).slice(0, 8) };
            }"""
            out["before"] = page.evaluate(probe)
            btn = page.get_by_role("button", name=re.compile(r"^ *easy apply", re.I))
            if not btn.count():
                ap = page.get_by_role("button", name=re.compile(r"apply on company", re.I))
                if not ap.count():
                    ap = page.get_by_role("link", name=re.compile(r"apply on company", re.I))
                if ap.count():
                    out["apply_label"] = ap.first.get_attribute("aria-label") or ap.first.inner_text()
                    out["apply_href"] = ap.first.get_attribute("href")
                    ap.first.click(timeout=5000)
                    page.wait_for_timeout(6000)
                    out["pages_after"] = [p_.url[:120] for p_ in page.context.pages]
                    page.screenshot(path=str(HOME / "logs" / "debug_apply.png"))
                    out["after_apply"] = page.evaluate(probe)
            if btn.count():
                btn.first.click(timeout=5000)
                page.wait_for_timeout(7000)
                out["after_easy_apply"] = page.evaluate(probe)
                page.screenshot(path=str(HOME / "logs" / "debug_easyapply.png"))
                out["shadow_dump"] = page.evaluate("""() => { const res = []; const walk = r => { for (const el of r.querySelectorAll('*')) if (el.shadowRoot) {
                    const sr = el.shadowRoot; res.push({ host: el.tagName + '#' + el.id + '.' + String(el.className).slice(0, 40),
                      text: (sr.textContent || '').replace(/\\s+/g, ' ').slice(0, 300), inputs: sr.querySelectorAll('input,select,textarea').length,
                      buttons: [...sr.querySelectorAll('button')].map(b => ((b.innerText || '').trim().slice(0, 30) + '|' + (b.getAttribute('aria-label') || ''))).slice(0, 15) });
                    walk(sr); } }; walk(document); return res; }""")
                out["url_after"] = page.url
            for fr in page.frames[1:]:
                try:
                    if "linkedin.com" in fr.url:
                        out.setdefault("frames", []).append({"url": fr.url[:100], "probe": fr.evaluate(probe),
                            "buttons": fr.evaluate("() => [...document.querySelectorAll('button')].map(b => ((b.innerText||'').trim().slice(0,40) + ' | ' + (b.getAttribute('aria-label')||'') + ' | ' + [...b.attributes].filter(a=>a.name.startsWith('data-')).map(a=>a.name).join(','))).slice(0,25)"),
                            "modal": fr.evaluate("() => { const m = document.querySelector('.jobs-easy-apply-modal, [data-test-modal], [role=dialog]'); return m ? (m.className + ' :: ' + (m.innerText||'').slice(0,300)) : null; }"),
                            "labels": fr.evaluate("() => [...document.querySelectorAll('label, legend')].map(l => (l.innerText||'').trim().slice(0,60)).slice(0,20)")})
                except Exception as e:
                    out.setdefault("frame_errors", []).append(str(e)[:120])
        except Exception as e:
            out["error"] = str(e)[:300]
        finally:
            (HOME / "logs" / "debug.json").write_text(json.dumps(out, indent=1))
            try:
                page.close()
            except Exception:
                pass
        return out

    # ---------------- per-site flows ----------------
    LI_NAV = re.compile(r"^\s*(next|continue|review|review your application|continue to next step)\s*$", re.I)
    LI_SUBMIT = re.compile(r"submit application", re.I)

    def li_button(self, page, pattern):
        for role in ("button",):
            loc = page.get_by_role(role, name=pattern)
            for i in range(min(loc.count(), 6)):
                el = loc.nth(i)
                try:
                    if el.is_visible():
                        return el
                except Exception:
                    pass
        return None

    def li_root(self, page):
        """Marks the Easy Apply dialog (found via its Next/Review/Submit button) and returns a CSS selector for it."""
        btn = self.li_button(page, self.LI_SUBMIT) or self.li_button(page, self.LI_NAV)
        if not btn:
            return None
        ok = btn.evaluate("""b => { document.querySelectorAll('[data-ja-root]').forEach(e => e.removeAttribute('data-ja-root'));
            let e = b; for (let i = 0; i < 25 && e.parentElement; i++) { e = e.parentElement;
              const t = e.innerText || ''; if (/apply to /i.test(t) && e.querySelectorAll('input, select, textarea, label').length) break; }
            e.setAttribute('data-ja-root', '1'); return true; }""")
        return '[data-ja-root="1"]' if ok else None

    def linkedin(self, page, job, pdf):
        progress(job.get("id"), "open", "Opening the job on LinkedIn")
        page.goto(job["url"], wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(4000)
        if re.search(r"/(login|authwall|checkpoint|uas/login)", page.url):
            return "problem", "LinkedIn isn't signed in inside the Job Agent Chrome window. Sign in there once (it stays signed in), then tap 🚀 Apply again.", []
        easy = self.li_button(page, re.compile(r"^\s*easy apply", re.I))
        if not easy:
            # company-site apply: button or link labelled "Apply" / "Apply on company website"
            ext = None
            for role in ("button", "link"):
                loc = page.get_by_role(role, name=re.compile(r"^\s*apply(\s+on\s+company\s+(site|website))?(\s+to\s+this\s+job)?\s*$", re.I))
                for i in range(min(loc.count(), 6)):
                    if loc.nth(i).is_visible():
                        ext = loc.nth(i); break
                if ext:
                    break
            if not ext:
                if page.get_by_text(re.compile(r"no longer accepting applications|applied \d+ (minute|hour|day|week)s? ago", re.I)).count():
                    return "problem", "LinkedIn says this job is closed or you've already applied.", []
                return "problem", "I couldn't find an Apply button on the LinkedIn page.", []
            before = len(page.context.pages)
            ext.click()
            page.wait_for_timeout(2500)
            if len(page.context.pages) == before:
                # LinkedIn's "Share your profile?" step: press Continue (your sharing setting is left as it is)
                cont = self.li_button(page, re.compile(r"^\s*continue", re.I))
                if not cont:
                    lk = page.get_by_role("link", name=re.compile(r"^\s*continue", re.I))
                    cont = next((lk.nth(i) for i in range(min(lk.count(), 4)) if lk.nth(i).is_visible()), None)
                if cont:
                    cont.click()
                    for _ in range(20):
                        page.wait_for_timeout(500)
                        if len(page.context.pages) > before:
                            break
            tgt = page.context.pages[-1] if len(page.context.pages) > before else page
            log("linkedin offsite ->", tgt.url[:100], "continue found:", bool(locals().get("cont")))
            tgt.wait_for_load_state("domcontentloaded")
            tgt.wait_for_timeout(2000)
            tgt.bring_to_front()
            if "linkedin.com" in tgt.url and tgt is page:
                return "problem", "LinkedIn didn't open the company's application page. Click Apply in the window yourself; I'll fill the form when it opens.", []
            return self.generic(tgt, dict(job, url=tgt.url), pdf, navigate=False)
        easy.click()
        page.wait_for_timeout(3000)
        all_unanswered, last_sig = [], None
        for step in range(15):
            page.wait_for_timeout(1500)
            root = self.li_root(page)
            if not root:
                if page.get_by_text(re.compile(r"application (was )?sent|your application was sent", re.I)).count():
                    return "problem", "LinkedIn shows the application as already sent.", []
                return "problem", "Easy Apply opened but I couldn't read the form. Please finish it in the window; I'll keep filling new steps.", list(dict.fromkeys(all_unanswered))
            frame = page.main_frame
            self.fill(frame, job, pdf, root=root)
            self.review_form(frame, job, root=root, rounds=2)
            unanswered = self.still_needed(frame, root)
            all_unanswered += unanswered
            self.uncheck_follow(page)
            if self.li_button(page, self.LI_SUBMIT):
                self.uncheck_follow(page)
                return "ready", "Easy Apply is on its final review screen and every answer was checked. I unticked \"Follow company\".", list(dict.fromkeys(all_unanswered))
            nxt = self.li_button(page, self.LI_NAV)
            if not nxt:
                return "ready", "Easy Apply needs you on this step. I'll keep filling new steps as you go.", list(dict.fromkeys(all_unanswered))
            sig = (page.locator(root).first.inner_text() or "")[:500]
            if sig == last_sig or unanswered:
                return "ready", "Easy Apply needs a few answers from you on this step. Fill the highlighted fields and click Next; I'll keep filling new steps as you go.", list(dict.fromkeys(all_unanswered))
            last_sig = sig
            nxt.click(timeout=5000)
            page.wait_for_timeout(1800)
            if page.locator(root).locator('[role=alert], [class*="error"], [id*="error"]').filter(has_text=re.compile(r"\w")).count():
                return "ready", "Easy Apply flagged something on this step. Fix the highlighted fields and click Next; I'll keep filling new steps as you go.", list(dict.fromkeys(all_unanswered))
        return "problem", "Easy Apply had more steps than expected.", list(dict.fromkeys(all_unanswered))

    def naukri(self, page, job, pdf):
        progress(job.get("id"), "open", "Opening the job on Naukri")
        page.goto(job["url"], wait_until="domcontentloaded", timeout=45000)
        if getattr(self, "_bg_apply", False):
            self.bg_hide(page, self._bg_apply if isinstance(self._bg_apply, int) and self._bg_apply is not True else 0)
        try:   # the Apply buttons load late on Naukri
            page.wait_for_selector("#apply-button, #company-site-button, button:has-text('Apply'), button:has-text('interested')", timeout=12000)
        except Exception:
            pass
        page.wait_for_timeout(1200)
        gone = "job-listings" not in page.url or page.get_by_text(re.compile(r"(job|this job) (is )?no longer (available|accepting)|job (has )?expired|this job has been removed", re.I)).count()
        if gone:
            return "expired", "This listing is no longer on Naukri (it opens a search page instead), so I moved it to Passed.", []
        ext = page.get_by_role("button", name=re.compile(r"apply on company (site|website)", re.I))
        if ext.count() and job.get("auto_click"):
            # batch / auto-pilot only does true one-click jobs: a company-site job is left for you (no tailoring, no form)
            return "skip_external", "This turned out to apply on the company's own site, not Naukri one-click, so I left it for you.", []
        if ext.count() and pdf is None:
            # it turned out to apply on the company's own site: hand back so a tailored resume gets built first
            return "needs_resume", "This Naukri job applies on the company's own site, so it needs a tailored resume.", []
        if ext.count():
            with page.context.expect_page(timeout=15000) as newp:
                ext.first.click()
            p2 = newp.value
            p2.wait_for_load_state("domcontentloaded")
            return self.generic(p2, dict(job, url=p2.url), pdf, navigate=False)
        if page.get_by_text(re.compile(r"^\s*applied\s*$", re.I)).count():
            return "applied", "Naukri shows you'd already applied to this job, so it's marked as applied.", []
        login = page.get_by_role("button", name=re.compile(r"login to apply|register to apply", re.I))
        note = "Naukri applies in one click with the resume on your Naukri profile. Review the job and click Apply yourself."
        if login.count():
            note = "Sign in to Naukri in this window first (it stays signed in). " + note
        self.uncheck_follow(page)
        if job.get("auto_click") and not login.count():
            # "Apply to all Naukri one-click" from the dashboard: you asked for these to be sent, so click Naukri's Apply
            btn = page.locator("#apply-button").or_(page.locator("button").filter(has_text=re.compile(r"^\s*(apply|apply now|i am interested|i'm interested)\s*$", re.I)))
            if not btn.count():
                try:
                    (HOME / "logs" / "naukri_noapply.html").write_text(page.content())
                except Exception:
                    pass
                log("naukri: no Apply button found on", page.url)
            if btn.count():
                progress(job.get("id"), "submit", "Clicking Apply on Naukri (one-click, your Naukri profile resume)")
                btn.first.click(timeout=8000)
                for _ in range(20):
                    page.wait_for_timeout(1000)
                    if self.naukri_chat_root(page):
                        return self.naukri_chat(page, job)
                    if page.get_by_text(re.compile(r"successfully applied|application (has been )?sent|you have applied", re.I)).count() or \
                       page.get_by_role("button", name=re.compile(r"^\s*applied\s*$", re.I)).count():
                        return "applied", "Applied on Naukri in one click with your Naukri profile resume.", []
                    if page.locator('[class*="chatbot"], [class*="Chatbot"]').filter(has_text=re.compile(r"\w")).count():
                        return self.naukri_chat(page, job)
                return "ready", "Clicked Apply on Naukri but couldn't confirm it went through. Please check the Job Agent window.", []
        note += " I'll untick any \"Follow company\" box that appears."
        return "ready", note, []

    def generic(self, page, job, pdf, navigate=True):
        url = job["url"]
        if navigate:
            if re.search(r"jobs\.lever\.co/[^/]+/[0-9a-f-]{20,}/?$", url):
                url = url.rstrip("/") + "/apply"
            elif re.search(r"jobs\.ashbyhq\.com/[^/]+/[0-9a-f-]{20,}/?$", url):
                url = url.rstrip("/") + "/application"
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(3500)
        if re.search(r"myworkdayjobs|workday", page.url, re.I) or page.get_by_text(re.compile(r"sign in|create account", re.I)).count() > 2:
            pass  # portals with accounts: fill what's visible, keep watching as you move through pages
        frame = self.best_frame(page)
        fields = self.collect(frame)
        if len([f for f in fields if f["kind"] != "checkbox"]) < 3:
            if self.click_text(frame, r"^\s*(apply( now| for this (job|position|role))?|i'?m interested|start application)\s*$"):
                page.wait_for_timeout(3500)
                if len(page.context.pages) and page.context.pages[-1] is not page:
                    page = page.context.pages[-1]
                frame = self.best_frame(page)
        if job.get("replace_file"):
            self.gform_clear_files(frame)  # swap a resume that's already attached for the new one
        if job.get("replace_cover"):
            self.gform_clear_files(frame, cover=True)
        filled, unanswered = self.fill(frame, job, pdf)
        rnotes, rsum = self.review_form(frame, job) if filled else ([], "")
        self.uncheck_follow(page)
        if not filled:
            return "problem", "This site needs you to sign in or start the application first. Do that in the window; I'll fill each page as it appears.", unanswered
        unanswered = self.still_needed(frame)
        checked = "every answer came from your saved profile" if rsum.startswith("all answers from") else ("a second AI reviewed every answer" + (f" ({rsum})" if rsum else ""))
        note = f"I filled {filled} required field(s), attached the resume where the form asked for it, and {checked}."
        if rnotes:
            note += " Reviewer notes: " + "; ".join(rnotes[:3])
        if re.search(r"workday|successfactors|taleo|oracle|icims", page.url, re.I):
            note += " This portal has several pages: click Next/Save and Continue yourself and I'll fill each new page."
        return "ready", note, unanswered

    # ---------------- main entry ----------------
    def check_attachment(self, job, pdf, subject=""):
        """Last look before a resume goes out by email: the role and the PDF's file name must be a plain job title and the real company.
        Returns (pdf, role, problem). A name it can correct is fixed on a copy of the PDF; problem is set when it can't be sure."""
        pdf = Path(pdf)
        m = re.match(r"^Alex_Sample_Resume - (?:(.+?) - )?(.+)\.pdf$", pdf.name)
        company, role = ((m.group(1) or "").strip(), m.group(2).strip()) if m else ("", "")
        role = tidy_role(role) or tidy_role(job.get("role")) or role
        post = re.sub(r"\s+", " ", job.get("jd") or "")[:1800]
        ai = {}
        try:
            body = {"model": "openai/gpt-oss-20b", "temperature": 0, "max_tokens": 300, "response_format": {"type": "json_object"},
                    "messages": [{"role": "system", "content": "You check the attachment of a job application email before it is sent. "
                                  "Reply with JSON only: {\"role\": the job title exactly as the post names the opening (a plain title of 2-7 words, "
                                  "e.g. 'Senior Product Manager', never a sentence, question, hashtag, location or the word Jobs), "
                                  "\"company\": the hiring company as the post names it, or \"\" if the post doesn't name one, "
                                  "\"ok\": true if the current file name and subject already show that role and company correctly, "
                                  "\"why\": what is wrong, in a few words}"},
                                 {"role": "user", "content": f"Current file name: {pdf.name}\nCurrent email subject: {subject}\nRecruiter post:\n{post}"}]}
            code, raw = ai_router.complete(body, "", log=log)
            if code == 200:
                txt = (json.loads(raw)["choices"][0]["message"]["content"] or "").strip()
                ai = json.loads(re.search(r"\{[\s\S]*\}", txt).group(0))
        except Exception as e:
            log("attachment check (AI):", str(e)[:120])
        ai_role = tidy_role(ai.get("role")) if isinstance(ai.get("role"), str) else ""
        in_post = ai_role and all(w in post.lower() for w in re.findall(r"[a-z]{3,}", ai_role.lower()))   # never a title the post doesn't use
        if ai_role and len(ai_role) <= 60 and len(ai_role.split()) <= 7 and in_post:
            if ai_role.lower() != role.lower():
                log(f"attachment check: role '{role}' -> '{ai_role}' ({str(ai.get('why') or '')[:80]})")
            role = ai_role
        ai_co = str(ai.get("company") or "").strip()
        if (not company or re.match(r"^(unknown|n/?a|none|confidential)$", company, re.I)) and ai_co and len(ai_co) <= 40 \
                and "@" not in ai_co and ai_co.lower() in post.lower():
            company = ai_co
        safe = lambda x: re.sub(r'[\\/:*?"<>|]+', " ", x).strip()
        problem = ""
        if not role or not ROLE_HEAD.search(role) or re.search(r"\?|\b(what|does|how|why|who|jobs?)\b", role, re.I) or len(role) > 70:
            problem = f"the role name still looks wrong ({role or 'empty'})"
        name = f"Alex_Sample_Resume - {safe(company) + ' - ' if company and not re.match(r'^(unknown|n/?a|none|confidential)$', company, re.I) else ''}{safe(role)}.pdf"
        if not problem and name != pdf.name:
            new = pdf.with_name(name)
            try:
                if not new.exists():
                    shutil.copy2(pdf, new)
                log(f"attachment check: file renamed '{pdf.name}' -> '{name}'")
                pdf = new
            except Exception as e:
                problem = f"couldn't fix the file name ({str(e)[:60]})"
        return pdf, role, problem

    def email_apply(self, job, pdf):
        """Recruiter-post jobs: no form, the application is an email. Creates a Gmail draft (AI-written note + tailored resume)."""
        to = (job.get("email") or "").strip()
        if not to:
            report(job, "problem", "This job came from a recruiter post but has no email address, so there's nothing to draft.")
            return
        auto = str(job.get("id")) in AP["send"]
        hold = auto and not ap_in_hours()    # outside 9 AM–8 PM: save it as a Gmail draft, sent automatically at 9 AM
        if auto and ap_already_sent(to, job.get("role") or ""):
            # last guard against duplicates: this recruiter already has an email from you for this role (sent, scheduled or held)
            AP["send"].discard(str(job.get("id")))
            rec_update({"job_id": job.get("id")}, status="applied")
            ap_log("email", job, to, "skipped", "already emailed (sent or scheduled) - no duplicate")
            report(job, "applied", f"Not sent again: {to} already has your email for this role (sent or scheduled in Gmail).")
            return
        if job.get("_resumed") and auto:
            try:
                if post_n8n("hunt-sent", {"email": to}, timeout=40).get("sent"):
                    AP["send"].discard(str(job.get("id")))
                    rec_update({"job_id": job.get("id")}, status="applied")
                    ap_log("email", job, to, "sent", "confirmed in Gmail Sent after a restart")
                    report(job, "applied", f"Your email to {to} had already gone out before the restart (found in Gmail Sent), so it wasn't sent again.")
                    return
            except Exception as e:
                log("resume check:", e)
        pdf, checked_role, att_problem = self.check_attachment(job, pdf, (art_find("note", job.get("id"), job.get("jd", ""), extra_key=to.lower()) or {}).get("data", {}).get("subject", ""))
        old_role = job.get("role") or ""
        if checked_role:
            job = dict(job, role=checked_role)
        if att_problem and auto:      # never send it with a wrong-looking name: a draft for you instead
            AP["send"].discard(str(job.get("id")))
            auto, hold = False, False
            progress(job.get("id"), "draft", f"Kept as a draft for you: {att_problem}")
        poster = poster_of(job)
        greet = greet_name(to, poster, job.get("company") or "")
        progress(job.get("id"), "draft", f"Writing the email to {to} (greeting: Hi {greet or 'Hiring Team'}) and " + ("preparing it for the 9 AM send (outside working hours)" if hold else "sending it (auto-pilot)" if auto else "creating the Gmail draft"))
        note = art_find("note", job.get("id"), job.get("jd", ""), extra_key=to.lower())
        if note and checked_role and old_role and old_role != checked_role:   # the email written earlier names the old, wrong role
            for k in ("subject", "text"):
                note["data"][k] = str(note["data"].get(k) or "").replace(old_role, checked_role)
        if note:
            progress(job.get("id"), "draft", f"Reused the email written at {note['created'][-5:]} (no new AI work); " + ("sending it" if auto else "creating the Gmail draft"))
        try:
            r = post_n8n_multipart("hunt-draft", {"to": to, "subject": (note or {}).get("data", {}).get("subject", ""), "text": (note or {}).get("data", {}).get("text", ""), "role": tidy_role(job.get("role")) or job.get("role") or "", "send": "hold" if hold else "true" if auto else "false", "cc": PROFILE.get("email") or "",
                                                  "company": job.get("company") or "", "recruiter": poster, "greet": greet or "Hiring Team",
                                                  "post": (job.get("jd") or "")[:6000], "facts": json.dumps(email_facts())}, {"resume": pdf})
        except Exception as e:
            r = {"ok": False, "error": str(e)[:150]}
        if r.get("ok") and r.get("text") and not note:
            try:
                art_save("note", job.get("id"), job.get("jd", ""), "", {"subject": r.get("subject", ""), "text": r.get("text", "")}, extra_key=to.lower())
            except Exception as e:
                log("artifact save (note):", e)
        AP["send"].discard(str(job.get("id")))
        if hold and r.get("ok") and r.get("id"):
            ap_hold_add(r["id"], job, to)
            rec_update({"job_id": job.get("id")}, status="scheduled")
            when = ap_next_slot()
            g = {"ok": False, "error": "no message id"}
            if r.get("msgId") or to:
                progress(job.get("id"), "draft", f"Scheduling it in Gmail for {when[-5:]} on {when[:10]}")
                g = self.gmail_schedule(r["msgId"], when, to=to)
            if g.get("ok"):
                _hold_set(str(r["id"]), state="gmail-scheduled", send_at=when, msg_id=r["msgId"])
                ap_log("email", job, to, "scheduled", f"scheduled in Gmail for {when}")
                report(job, "ready", f"Prepared outside working hours: the email to {to} is scheduled in Gmail for {g.get('when') or when} (see Gmail → Scheduled; cancel it there if you want).")
            else:
                ap_log("email", job, to, "scheduled", "held as a draft for 9 AM")
                log(f"gmail schedule failed for {to}: {g.get('error')}")
                report(job, "ready", f"Prepared outside working hours: the email to {to} is saved as a Gmail draft and the Job Agent sends it from 9 AM (Gmail's Schedule send didn't work this time: {str(g.get('error'))[:80]}).")
            return
        if r.get("ok") and r.get("sent"):
            ap_mark_sent_now()
            rec_update({"job_id": job.get("id")}, status="applied")
            ap_log("email", job, to, "sent")
            report(job, "applied", f"Auto-pilot emailed {to} with your tailored resume (you're CC'd).")
        elif r.get("ok") and auto:
            why = "the email text didn't pass the final check, so it wasn't sent; it's left in Gmail Drafts for you to fix and send"
            rec_update({"job_id": job.get("id")}, status="failed", fail_note=why)
            ap_log("email", job, to, "failed", why)
            report(job, "problem", f"Not sent: {why} (to {to}).")
        elif r.get("ok"):
            rec_update({"job_id": job.get("id")}, status="draft")
            report(job, "ready", f"A Gmail draft to {to} is ready with your tailored resume attached. Review it in Gmail and press Send, then mark it applied.")
        else:
            rec_update({"job_id": job.get("id")}, status="failed", fail_note="couldn't create the email: " + str(r.get("error") or "unknown error")[:120])
            report(job, "problem", "Couldn't create the Gmail draft (" + str(r.get("error") or "unknown error")[:120] + ").")

    def ocr_post(self, page, p):
        """Screenshots the post's images / document pages and reads them with OCR."""
        out = []
        try:
            box = page.locator(f'[data-ja="{p["idx"]}"]').first
            box.scroll_into_view_if_needed(timeout=3000)
            page.wait_for_timeout(700)
            shots = []
            if p.get("doc"):
                d = box.locator('iframe[src*="document"], iframe[title*="ocument"], [class*="document-s-container"], [class*="feed-shared-document"]').first
                if d.count():
                    shots.append(d.screenshot(timeout=6000))
                    for _ in range(3):   # a few more pages of a PDF carousel
                        try:
                            nxt = d.content_frame.get_by_role("button", name=re.compile(r"next", re.I)).first
                            if not nxt.count():
                                break
                            nxt.click(timeout=2000)
                            page.wait_for_timeout(900)
                            shots.append(d.screenshot(timeout=6000))
                        except Exception:
                            break
            imgs = box.locator("img")
            for i in range(min(imgs.count(), 8)):
                if len(shots) >= 5:
                    break
                im = imgs.nth(i)
                try:
                    bb = im.bounding_box()
                    if not bb or bb["width"] < 250 or bb["height"] < 120:
                        continue
                    if im.evaluate("e => !!e.closest('a[href*=\"/in/\"]') || /avatar|EntityPhoto|ghost|profile|actor/i.test((e.className||'')+' '+(e.alt||''))"):
                        continue
                    shots.append(im.screenshot(timeout=6000))
                except Exception:
                    continue
            for png in shots:
                t = ocr_png(png)
                if t.strip():
                    out.append(t)
        except Exception as e:
            log("post OCR:", str(e)[:120])
        txt = "\n".join(out)
        try:   # last OCR results, for troubleshooting
            fp = HOME / "logs" / "ocr_last.txt"
            with open(fp, "a" if fp.exists() and fp.stat().st_size < 200000 else "w") as f:
                f.write(f"\n===== {time.strftime('%H:%M:%S')} {p.get('name', '')}\n{txt[:3000]}\n")
        except Exception:
            pass
        txt = re.sub(r"\s*@\s*", "@", txt)          # OCR often splits "name @ company.com"
        txt = re.sub(r"(?<=@[\w-])\s*\.\s*(?=[a-z]{2,})", ".", txt, flags=re.I)
        return ("[Text from the post's image or PDF]\n" + txt[:2500]) if txt.strip() else ""

    def search_posts(self, queries, limit=50, india_only=True, reloc=True, gulf=True):
        """Fresh LinkedIn posts (last 24h, newest first) that ask candidates to email a CV; keeps the ones with an email address."""
        from urllib.parse import quote
        STATE.update(posts_running=True, posts_msg="Searching LinkedIn posts…")
        need_you = False
        try:
            page = self.bg_page()
        except Exception:
            self.ctx = None            # the Job Agent window was closed: start a new one
            try:
                page = self.bg_page()
            except Exception as e:
                STATE.update(posts_running=False, posts_msg="Couldn't open the Job Agent window: " + str(e)[:80])
                progress("posts", "error", STATE["posts_msg"], "error")
                return
        mine = {PROFILE.get("email", "").lower()}
        items, seen_keys = rec_load(), set()
        LEARN_CACHE["t"] = 0
        blocked, skipped_n = learned_blocked(), 0
        bodyk = lambda t: "b:" + hashlib.md5(re.sub(r"\W+", "", (t or "").lower())[:400].encode()).hexdigest()
        for it in items:
            seen_keys.add(it.get("key"))
            seen_keys.add(",".join(it.get("emails") or []) + "|" + (it.get("role") or ""))
            seen_keys.add(bodyk(it.get("text")))
        found = 0
        queries = [x for x in queries if x.strip()]
        if reloc:   # roles abroad that sponsor a visa / relocation: one extra search per role (first 3 roles)
            roles = []
            for q in queries:
                m = re.findall(r'"([^"]+)"', q)
                if m and m[0].lower() not in roles and not re.search(r"relocat|visa|sponsor", q, re.I):
                    roles.append(m[0].lower())
            queries = queries[:6] + [f'"{r}" relocation visa sponsorship' for r in roles[:3]
                                     if not any(re.search(r"relocat|visa", x, re.I) and r in x.lower() for x in queries)]
        if gulf:    # Gulf openings (UAE, Saudi Arabia, Qatar, Kuwait, Oman, Bahrain): one extra search per role (first 3 roles)
            groles = []
            for q in queries:
                m = re.findall(r'"([^"]+)"', q)
                if m and m[0].lower() not in groles and not re.search(r"relocat|visa|sponsor|dubai|riyadh|doha|gulf", q, re.I):
                    groles.append(m[0].lower())
            queries = queries + [f'"{r}" hiring (Dubai OR "Abu Dhabi" OR Riyadh OR Jeddah OR Doha OR Kuwait OR Muscat OR Bahrain)' for r in groles[:3]]
        if auto_cfg().get("remote", True):   # remote openings, in India or worldwide: one extra search for each of the first 2 roles
            rroles = []
            for q in queries:
                m = re.findall(r'"([^"]+)"', q)
                if m and m[0].lower() not in rroles and not re.search(r"relocat|visa|sponsor|dubai|riyadh|doha|gulf|remote", q, re.I):
                    rroles.append(m[0].lower())
            queries = queries + [f'"{r}" remote hiring' for r in rroles[:2] if not any("remote" in x.lower() and r in x.lower() for x in queries)]
        nav_fail = 0   # searches in a row whose page wouldn't load
        try:
            for q in queries[:15]:
                if found >= limit or STATE.get("posts_stop"):
                    break
                STATE["posts_msg"] = f"Searching: {q}"
                if page.is_closed():   # the Job Agent window was closed mid-search: carry on in a fresh one
                    page = self.bg_page()
                progress("posts", "search", f"Searching LinkedIn posts: {q}")
                url = ("https://www.linkedin.com/search/results/content/?keywords=" + quote(q)
                       + "&datePosted=%22past-24h%22&sortBy=%22date_posted%22")
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=45000)
                except Exception as e:   # network blip or slow LinkedIn page: try once more, then skip this one search instead of losing the whole run
                    log(f"posts search '{q}': page didn't load ({(str(e).splitlines() or [''])[0][:120]}), trying once more")
                    time.sleep(5)
                    try:
                        if page.is_closed():
                            page = self.bg_page()
                        page.goto(url, wait_until="domcontentloaded", timeout=45000)
                    except Exception as e2:
                        nav_fail += 1
                        log(f"posts search '{q}': skipped, page still didn't load ({(str(e2).splitlines() or [''])[0][:120]})")
                        if nav_fail >= 2:
                            log("posts search: stopping early, LinkedIn pages aren't loading (network?); keeping what was found")
                            break
                        continue
                nav_fail = 0
                page.wait_for_timeout(4500)
                if "login" in page.url or "checkpoint" in page.url:
                    STATE["posts_msg"] = "LinkedIn wants you to sign in again in the Job Agent window."
                    need_you = True
                    break
                for _ in range(7):   # scrolls by script, so it also works while the window is minimized
                    page.evaluate("() => { window.scrollBy(0, 3500); const m = document.querySelector('main, .scaffold-finite-scroll'); if (m) m.scrollTop += 3500; }")
                    page.wait_for_timeout(1300)
                page.evaluate(r"""() => { for (const b of document.querySelectorAll('button, [role=button]')) { const t = (b.innerText || '').trim(); if (/^(…\s*)?(see\s+)?more$/i.test(t)) { try { b.click(); } catch (e) {} } } }""")
                page.wait_for_timeout(1200)
                posts = page.evaluate(r"""() => {
                  const out = [], seen = new Set();
                  let conts = [...document.querySelectorAll('[data-urn*="activity"], [data-id*="activity"], [data-chameleon-result-urn*="activity"]')];
                  if (!conts.length) conts = [...document.querySelectorAll('[role="listitem"], li, div[data-view-name]')];
                  for (const c of conts) {
                    const t = (c.innerText || '').trim();
                    if (t.length < 60) continue;
                    const attr = ['data-urn', 'data-id', 'data-chameleon-result-urn'].map(a => c.getAttribute(a)).find(v => v && /activity/.test(v)) || '';
                    let urn = (attr.match(/urn:li:activity:\d+/) || [''])[0];
                    if (!urn) { const h = c.outerHTML.replace(/%3A/gi, ':'); const m = h.match(/urn:li:(?:activity|ugcPost|share):\d{10,}/); if (m) urn = m[0]; }
                    let link = urn ? 'https://www.linkedin.com/feed/update/' + urn + '/' : '';
                    if (!link) { const a = c.querySelector('a[href*="/feed/update/"], a[href*="/posts/"]'); if (a) link = a.href.split('?')[0]; }
                    const au = c.querySelector('a[href*="/in/"]');
                    const name = au ? ((au.innerText || au.getAttribute('aria-label') || '').trim().split('\n')[0]) : '';
                    const key = urn || t.slice(0, 160);
                    if (seen.has(key)) continue; seen.add(key);
                    const idx = out.length; c.setAttribute('data-ja', String(idx));
                    const media = [...c.querySelectorAll('img')].filter(im => { const r = im.getBoundingClientRect();
                      return (im.naturalWidth || r.width) >= 300 && r.height >= 120 && !im.closest('a[href*="/in/"]') && !/avatar|EntityPhoto|ghost|profile|actor/i.test((im.className || '') + ' ' + (im.alt || '')); }).length;
                    const doc = !!c.querySelector('iframe[src*="document"], iframe[title*="ocument"], [class*="document-s-container"], [class*="feed-shared-document"], [data-test-id*="document"]');
                    out.push({ urn, link, name, profile: au ? au.href.split('?')[0] : '', text: t.slice(0, 3000), idx, media, doc });
                  }
                  return out; }""")
                quoted = re.findall(r'"([^"]+)"', q)
                role_phrase = (quoted[0] if quoted else re.sub(r"\b(hiring|we're|we are|email|e-mail|mail|send|share|your|cv|resume|résumé|jobs?|opening|urgent|now)\b", " ", q, flags=re.I)).strip().lower()
                role_re = re.compile(r"\b" + r"\W+".join(map(re.escape, role_phrase.split())) + r"s?\b", re.I) if role_phrase else None
                kept = 0
                ocr_left = 10
                for p in posts:
                    # a flyer image or a PDF/document post: read the words in it (offline macOS OCR) when the text has no email
                    if (p.get("media") or p.get("doc")) and ocr_left > 0 and not re.search(r"[\w.+-]+@[\w-]+\.", p["text"]):
                        ocr_left -= 1
                        extra = self.ocr_post(page, p)
                        if extra:
                            p["text"] += "\n" + extra
                            p["ocr"] = True
                    lines = [l.strip() for l in p["text"].split("\n") if l.strip()]
                    if lines and lines[0].lower() in ("feed post", "post"):
                        lines = lines[1:]
                    ai = next((i for i, l in enumerate(lines[:12]) if re.match(r"^\d+\s?(s|m|h|d|w|mo|yr)\b\s*[•·]?", l)), None)
                    if ai is not None:
                        p["name"] = p["name"] or lines[0]
                        p["headline"] = " ".join(l for l in lines[1:ai] if not re.match(r"^[•·]|^(1st|2nd|3rd\+?)$|^follow$|^connect$", l, re.I))[:160]
                        p["age_txt"] = re.match(r"^(\d+\s?(?:s|m|h|d|w|mo|yr))", lines[ai]).group(1).replace(" ", "")
                        body = [l for l in lines[ai + 1:] if l.lower() not in ("follow", "connect", "…more", "...more", "see more")]
                        p["body"] = "\n".join(body)[:5500]
                    else:
                        p["body"] = p["text"]
                    gm = re.match(r"^(.+?)\s*[•·]\s*(1st|2nd|3rd\+?)\b", p.get("headline") or "")
                    if gm:  # a post inside a LinkedIn group: the first line is the group, the person comes next
                        p["headline"], p["name"] = "Posted in " + (lines[0] if lines else "a group"), gm.group(1).strip()
                    p["body"] = re.sub(r"^(Join|Follow)\n", "", p["body"])
                    if is_seeker_post(p["body"]):
                        continue  # a job seeker's own post, not a recruiter
                    if p.get("ocr") and not ocr_email_ok(p["body"], p["text"]):
                        continue  # the only email came from a picture that isn't a hiring flyer (a certificate, a letterhead)
                    if role_re and not role_re.search(p["body"]):
                        continue  # the post is for some other role
                    is_india = bool(INDIA_RE.search(p["body"])) and not US_RE.search(p["body"])
                    is_reloc = bool(RELOC_RE.search(p["body"])) and not BENCH_RE.search(p["body"]) and not NO_SPONSOR_RE.search(p["body"])
                    is_gulf = bool(GULF_RE.search(p["body"])) and not US_RE.search(p["body"])
                    if is_gulf and is_india:   # "candidates from India can apply" vs "Location: Pune": the job's own location line decides
                        lm = re.search(r"(?:location|based (?:in|at|out of)|work location|job location|place of work)\s*[:\-–]?\s*([^\n]{0,80})", p["body"], re.I)
                        if lm and INDIA_RE.search(lm.group(1)) and not GULF_RE.search(lm.group(1)):
                            is_gulf = False
                    if is_gulf:
                        region = "Gulf, locals only" if (GULF_LOCAL_RE.search(p["body"]) or ARABIC_RE.search(p["body"])) else "Gulf"
                    else:
                        region = "India" if is_india else "Abroad + relocation" if is_reloc else "Other"
                    rk = remote_kind(p["body"])
                    if rk == "world" and region not in ("India", "Gulf"):
                        region = "Remote (worldwide)"
                    allowed = {"India"} | ({"Abroad + relocation"} if reloc else set()) | ({"Gulf"} if gulf else set()) | \
                              ({"Remote (worldwide)"} if auto_cfg().get("remote", True) else set())
                    if india_only and region not in allowed:
                        continue  # not a location you asked for (or a Gulf role only for people already there)
                    emails = sorted({e.lower().strip(".") for e in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", p["text"])
                                     if not re.search(r"\.(png|jpe?g|gif|webp)$", e, re.I)} - mine)
                    if not emails or not re.search(r"hiring|opening|looking for|vacanc|position|role|opportunit|join", re.sub(r"#\w+", " ", p["text"]), re.I):
                        continue
                    key = p["urn"] or hashlib.md5(p["text"][:300].encode()).hexdigest()
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    skip_why, real_cat = listing_verdict(p["body"], emails, blocked)
                    if skip_why:
                        skipped_n += 1
                        log(f"post not listed ({skip_why[:90]}): {p.get('name', '')[:40]}")
                        continue
                    dkey = ",".join(emails) + "|" + (role_phrase or "")
                    if dkey in seen_keys:
                        continue  # same recruiter email for the same role from another poster
                    seen_keys.add(dkey)
                    if bodyk(p["body"]) in seen_keys:
                        continue  # the same post found again under another search
                    seen_keys.add(bodyk(p["body"]))
                    name = re.sub(r"\s*(•.*|View .*profile.*|\d(st|nd|rd|th)\+?)$", "", p["name"]).strip()[:80]
                    if not p["link"] and p["profile"]:
                        p["link"] = p["profile"].rstrip("/") + "/recent-activity/all/"  # LinkedIn hides this post's own link
                    items.insert(0, {"key": key, "found": time.strftime("%Y-%m-%d %H:%M"), "query": q, "role": role_phrase, "name": name,
                                     "headline": p.get("headline", ""), "profile": p["profile"], "link": p["link"] or url, "emails": emails[:30],
                                     "age": p.get("age_txt", ""), "text": p["body"], "status": "new", "job_id": "",
                                     "region": region, "remote": bool(rk), "category": real_cat or canon_category(role_phrase) or "Other", "starred": False, "ocr": bool(p.get("ocr")),
                                     **({"status": "dismissed", "prev_status": "new", "auto_note": deal_note(p["body"])} if deal_note(p["body"]) else
                                        {"status": "dismissed", "prev_status": "new", "auto_note": skip_company_note("", p["body"], emails)} if skip_company_note("", p["body"], emails) else {})})
                    kept += 1
                    found += 1
                log(f"posts search '{q}': {len(posts)} posts read ({sum(1 for x in posts if x.get('media') or x.get('doc'))} with an image/PDF, "
                    f"{10 - ocr_left} read by OCR, {sum(1 for x in posts if x.get('ocr'))} had text in it), {kept} new with an email")
                try:
                    (HOME / "logs" / "posts_last.html").write_text(page.content())  # last results page, for troubleshooting
                except Exception:
                    pass
                if not page.is_closed():
                    page.wait_for_timeout(2500)
            rec_save(items[:found])  # new posts were inserted at the front; older rows stay untouched in the database
            STATE["posts_msg"] = (f"Paused. Kept {found} new post{'s' if found != 1 else ''} found before pausing." if STATE.get("posts_stop") else
                                  f"Found {found} new recruiter post{'s' if found != 1 else ''} with an email.")
            progress("posts", "done", STATE["posts_msg"], "done")
        except Exception:
            try:   # keep the posts found before the error, and don't leave the search showing as running
                rec_save(items[:found])
                STATE["posts_msg"] = f"Search stopped by an error; kept {found} new post{'s' if found != 1 else ''} found before it."
                progress("posts", "error", STATE["posts_msg"], "error")
            except Exception:
                pass
            raise
        finally:
            STATE.update(posts_running=False, posts_stop=False, posts_at=time.strftime("%H:%M"))
            self.bg_done(page, keep=need_you)

    def apply(self, job, pdf):
        # last guard for every route in (drafts being finished, retries, resumes, Naukri 1-click): companies you can't apply to now
        sk = skip_company_note(job.get("company"), job.get("jd") if (job.get("applyType") or "").lower() == "email" else "",
                               [job.get("email")] if job.get("email") else [])
        if sk:
            AP["send"].discard(str(job.get("id")))
            try:
                post_n8n("hunt-set", {"id": job.get("id"), "status": "Skipped"}, timeout=30)
            except Exception:
                pass
            meta_set(job.get("id"), note="Skipped automatically: " + sk)
            rec_update({"job_id": job.get("id")}, status="dismissed", auto_note=sk)
            progress(job.get("id"), "error", "Skipped: " + sk, "done")
            log("skipped", job.get("id"), sk)
            return
        if str(job.get("id")) in BATCH["auto"]:
            job = dict(job, auto_click=True)
        self.cur_job = job
        self.locked = set()
        report(job, "filling")
        if (job.get("applyType") or "").lower() == "email":
            return self.email_apply(job, pdf)
        url = job.get("url") or ""
        if job.get("auto_click") and "naukri.com" in url:
            # Naukri 1-click: works in the background (window kept minimized, focus handed back to the window you're in)
            pid = self._front_pid()
            ctx = self.apply_ctx()
            blanks = [p for p in ctx.pages if not p.is_closed() and (p.url or "about:blank") in self.BLANK]
            page = blanks[0] if blanks else ctx.new_page()
            self.bg_hide(page, pid)
            self._bg_apply = pid or True
        else:
            ctx = self.apply_ctx()
            page = ctx.new_page()
            self._window_state(page, "normal")   # the window may be minimized from a background search: you need to see this one
            page.bring_to_front()
            self._bg_apply = False
        t = (job.get("applyType") or "").lower()
        try:
            if "linkedin.com" in url:
                status, note, unanswered = self.linkedin(page, job, pdf)
            elif "naukri.com" in url:
                status, note, unanswered = self.naukri(page, job, pdf)
            elif "myworkdayjobs.com" in url or "myworkdaysite.com" in url:
                status, note, unanswered = self.workday(page, job, pdf)
            else:
                status, note, unanswered = self.generic(page, job, pdf)
            form_url = ctx.pages[-1].url if ctx.pages else url
        except Exception as e:
            form_url = url
            log(traceback.format_exc())
            status, note, unanswered = "problem", f"Something went wrong while filling ({str(e)[:120]}). The page is open for you.", []
        if status == "expired":
            meta_set(job.get("id"), note=note)
            progress(job.get("id"), "error", note, "done")
            try:
                post_n8n("hunt-set", {"id": job.get("id"), "status": "Skipped"}, timeout=30)
            except Exception as e:
                log("hunt-set:", e)
            JOBS["t"] = 0
            try:
                page.close()
            except Exception:
                pass
            return
        if status == "skip_external":
            # stays in To decide as a company-site job (Apply there builds a tailored resume as usual)
            meta_set(job.get("id"), external=True, note=note)
            progress(job.get("id"), "error", note, "error")
            try:
                post_n8n("hunt-set", {"id": job.get("id"), "status": "Sent"}, timeout=30)
            except Exception as e:
                log("hunt-set:", e)
            JOBS["t"] = 0
            try:
                page.close()
            except Exception:
                pass
            return
        if status == "needs_resume":
            report(dict(job, applyType="naukri-external"), status, note)
            try:
                page.close()
            except Exception:
                pass
            return
        report(job, status, note, unanswered)
        if status == "applied":   # batch one-click apply already confirmed on the page
            try:
                page.close()
            except Exception:
                pass
            return
        if status == "problem" and re.search(r"already applied|closed", note, re.I):
            return  # nothing to watch: never log these as new applications
        # Remember which open pages ALREADY show "applied"-type text, so only a NEW confirmation counts
        pre = set()
        for p_ in ctx.pages:
            try:
                if CONFIRM.search(p_.evaluate("() => document.body ? document.body.innerText.slice(0, 20000) : ''")):
                    pre.add(id(p_))
            except Exception:
                pass
        self.watchers.append({"job": job, "pdf": pdf, "ctx": ctx, "deadline": time.time() + WATCH_MINUTES * 60,
                              "seen": set(), "sig": None, "done": False, "pre": pre, "form_url": form_url, "pages": {id(p_) for p_ in ctx.pages}})

    # ---------------- watching for submission ----------------
    def tick(self):
        for w in list(self.watchers):
            if w["done"] or time.time() > w["deadline"]:
                self.watchers.remove(w)
                continue
            try:
                pages = [p for p in w["ctx"].pages if not p.is_closed()]
            except Exception:
                pages = []
            if not pages:
                self.watchers.remove(w)
                continue
            for p in pages:
                try:
                    body = p.evaluate("() => document.body ? document.body.innerText.slice(0, 20000) : ''")
                except Exception:
                    continue
                self.uncheck_follow(p)  # every site: follow-company / newsletter / job-alert opt-ins
                if id(p) not in w["pages"]:
                    w["pages"].add(id(p))  # a page opened after filling (e.g. the confirmation tab) starts clean
                if CONFIRM.search(body) and id(p) not in w["pre"] and w["job"].get("url", "")[:40] and self.belongs(p, w):
                    w["done"] = True
                    report(w["job"], "applied", "Confirmation page detected")
                    break
                # co-pilot mode: new page/step with empty fields -> fill them
                try:
                    frame = self.best_frame(p)
                    root = None
                    if "linkedin.com" in p.url:
                        root = self.li_root(p)
                        if not root:
                            continue
                    elif "naukri.com" in p.url:
                        root = self.naukri_chat_root(p)
                        if not root:
                            continue  # only the apply questionnaire is ever filled on Naukri
                    fields = self.collect(frame, root)
                    empties = [f for f in fields if not f.get("value") and f["kind"] in ("text", "textarea", "select", "radio", "file", "combo", "listbtn")]
                    sig = hashlib.md5((p.url + "|" + "|".join(sorted(f.get("label", "") for f in empties))).encode()).hexdigest()
                    if empties and sig not in w["seen"]:
                        w["seen"].add(sig)
                        n, _ = self.fill(frame, w["job"], w["pdf"], root=root)
                        if n:
                            log("co-pilot filled", n, "fields on", p.url[:80])
                            self.review_form(frame, w["job"], root=root, rounds=1)
                        if "linkedin.com" in p.url:
                            self.uncheck_follow(p)
                        if "workday" in p.url and n:
                            log("co-pilot: Workday page filled, waiting for you to review and click Save and Continue")
                except Exception:
                    pass

    NK_STATE_JS = r"""(sel) => {
      const d = document.querySelector(sel);
      const vis = e => !!(e && (e.offsetParent || e.getClientRects().length));
      if (!d || !vis(d)) return null;
      const userish = e => { for (let x = e; x && x !== d; x = x.parentElement) if (/user|self|right|send|btn|button|footer|input|action|chip|option|radio|check/i.test(String(x.className || ''))) return true; return false; };
      const ok = e => vis(e) && !userish(e) && e.tagName !== 'BUTTON' && !e.closest('button, label') && !e.querySelector('input, [contenteditable=true], textarea, button');
      let pool = [...d.querySelectorAll('li.botItem .botMsg, .botMsg')].filter(vis);
      if (!pool.length) pool = [...d.querySelectorAll('[class*="botMsg"], [class*="BotMsg"], [class*="botItem"], [class*="bot_"], [class*="Bot"]')].filter(ok);
      if (!pool.length) pool = [...d.querySelectorAll('[class*="msg"], [class*="Msg"], li')].filter(ok);
      const msgs = pool.map(e => (e.innerText || '').trim()).filter(t => t && t.length < 600 && !/^(save|submit|send|next|skip|continue)$/i.test(t) && !/thank you for showing interest|kindly answer all/i.test(t));
      const q = msgs.length ? msgs[msgs.length - 1] : '';
      const lab = (r) => ((r.id && d.querySelector(`label[for="${CSS.escape(r.id)}"]`) || r.closest('label') || r.parentElement || {}).innerText || r.value || '').trim();
      const radios = [...d.querySelectorAll('input[type=radio]')].filter(r => vis(r) || vis(r.parentElement)).map(r => ({ id: r.id, label: lab(r) })).filter(r => r.label);
      const checks = [...d.querySelectorAll('input[type=checkbox]')].filter(r => vis(r) || vis(r.parentElement)).map(r => ({ id: r.id, label: lab(r) })).filter(r => r.label);
      const chips = [...d.querySelectorAll('[class*="chip"], [class*="Chip"], [class*="suggestion"], [class*="Suggestion"]')]
        .filter(e => vis(e) && !e.querySelector('[class*="chip"], [class*="Chip"]')).map(e => (e.innerText || '').trim()).filter(t => t && t.length < 120);
      const tx = [...d.querySelectorAll('[contenteditable=true], textarea, input[type=text], input[type=number], input:not([type])')].filter(vis);
      const sels = [...d.querySelectorAll('select')].filter(vis).map(x => ({ id: x.id, opts: [...x.options].map(o => o.text.trim()).filter(t => t && !/^(select|choose|--)/i.test(t)) }));
      const checked = [...d.querySelectorAll('input[type=radio]:checked, input[type=checkbox]:checked')].length;
      return { q, radios, checks, chips, sels, checked, text: tx.length > 0, sig: d.innerText.length + '|' + q + '|' + checked };
    }"""

    @staticmethod
    def nk_fallback(q, opts):
        """A truthful answer when your profile has nothing for it (a skill you haven't used): 0 years / No / the lowest option."""
        ql = q.lower()
        if opts:
            for want in (r"^\s*(0|zero|none|no|nil|not applicable|n/?a)\b", r"less than|<\s*1|^\s*1\b"):
                for o in opts:
                    if re.search(want, o, re.I):
                        return o
            nums = [(float(re.findall(r"\d+(?:\.\d+)?", o)[0]), o) for o in opts if re.search(r"\d", o)]
            return min(nums)[1] if nums else ""
        if re.search(r"salary|ctc|lpa|lakh|budget|compensation|package|pay\b|stipend|bond|deposit|fee", ql):
            return ""             # money questions are never guessed: left for you
        if re.search(r"okay|ok to|comfortable|willing|open to|available|ready to|agree|can you join|wfo|work from office|office|onsite|on-site|hybrid|shift|travel|relocat|commute", ql):
            return "Yes"          # you're open to these (relocation, office, travel, shifts)
        if re.search(r"how many|years|yrs|months", ql) or (re.search(r"experience (in|with)", ql) and not re.search(r"\b(do|did|have|has)\b you", ql)):
            return "0"
        if re.search(r"\b(do|did|have|has|can)\b you", ql) and \
                re.search(r"experience|worked|work(ed)? (on|with)|knowledge|certif|hands[- ]on|skill|tool|expertise|exposure|familiar|used|proficien", ql):
            return "No"           # a skill / tool / certification your profile doesn't show
        return ""                 # anything else (passport, "why this role"...) isn't guessed: left for you

    @staticmethod
    def nk_pick(ans, opts):
        """One of the offered options for an answer: exact or close match, else for numbers the nearest option not above it."""
        p = pick_option(ans, opts)
        if p:
            return p
        a = str(ans).strip().lower()
        for o in opts:
            if a and (a in o.lower() or o.lower().strip(" .") in a):
                return o
        m = re.match(r"^\s*(\d+(?:\.\d+)?)", a)
        if m:
            n = float(m.group(1))
            nums = []
            for o in opts:
                mm = re.findall(r"\d+(?:\.\d+)?", o)
                if mm:
                    lo = float(mm[0]); hi = float(mm[-1])
                    if re.search(r"\+|above|more than|or more", o, re.I):
                        hi = 1e9
                    if lo <= n <= hi:
                        return o
                    nums.append((lo, o))
            below = [x for x in nums if x[0] <= n]
            if below:
                return max(below)[1]
            if nums:
                return min(nums)[1]
        return None

    def naukri_chat(self, page, job):
        """Answers Naukri's recruiter-questions chat one question at a time and presses Save after each."""
        jid = job.get("id")
        sel = None
        for _ in range(5):
            sel = self.naukri_chat_root(page)
            if sel:
                break
            page.wait_for_timeout(800)
        answered, stuck, last_sig = [], 0, ""
        for _ in range(25):
            st = page.evaluate(self.NK_STATE_JS, sel) if sel else None
            if not st:
                page.wait_for_timeout(1500)
                if page.get_by_text(re.compile(r"successfully applied|application (has been )?sent|you have applied|applied successfully", re.I)).count() or \
                   page.get_by_role("button", name=re.compile(r"^\s*applied\s*$", re.I)).count():
                    return "applied", f"Applied on Naukri in one click; answered the recruiter's {len(answered)} question(s): " + "; ".join(answered)[:300], []
                sel = self.naukri_chat_root(page)
                if not sel:
                    return "ready", "Answered Naukri's questions (" + "; ".join(answered)[:300] + ") but couldn't confirm it was sent. Please check the Job Agent window.", []
                continue
            if st["sig"] == last_sig:
                stuck += 1
                if stuck >= 3:
                    break
                page.wait_for_timeout(1200)
                continue
            stuck, last_sig = 0, st["sig"]
            q = re.sub(r"\s+", " ", st["q"]).strip()
            if not q:
                last_sig = ""
                stuck += 1
                if stuck >= 6:
                    break
                page.wait_for_timeout(1000)
                continue
            if re.search(r"thank you for (your )?(responses|answers|applying)|successfully applied|application (has been )?(sent|submitted)|applied successfully", q, re.I):
                for _ in range(6):
                    page.wait_for_timeout(1000)
                    if page.get_by_text(re.compile(r"successfully applied|you have applied|applied successfully|application (has been )?sent", re.I)).count() or \
                       page.get_by_role("button", name=re.compile(r"^\s*applied\s*$", re.I)).count():
                        break
                return "applied", f"Applied on Naukri; answered the recruiter's {len(answered)} question(s): " + "; ".join(answered)[:300], []
            multi = bool(st["checks"]) and not st["radios"]
            opts = [r["label"] for r in st["radios"]] or [r["label"] for r in st["checks"]] or (st["sels"][0]["opts"] if st["sels"] else []) or st["chips"]
            kind = ("checkbox" if multi else "select" if st["sels"] and not st["radios"] else "radio") if opts else ("textarea" if re.search(r"describe|explain|tell us|why|comment|brief|summar|cover", q, re.I) else "text")
            ans = rule_answer(q, kind, opts, job)
            if ans == "__leave__":     # salary bands / variable pay: your expected CTC decides, never a guess
                ans = P.get("expected_ctc", "") if re.search(r"expect", q, re.I) else ("0" if re.search(r"variable|bonus|incentive", q, re.I) else "")
            if ans in (None, ""):
                ans = self.ask_ai([{"kind": kind, "label": q + (" (you may pick more than one)" if multi else "")
                                    + " — answer only from the candidate's verified experience; a skill or tool not in it means 0 years / No",
                                    "options": opts, "required": True}], job).get(0, "")
            ans = str(ans or "").strip()
            if not ans:
                ans = self.nk_fallback(q, opts)
                if ans:
                    log("naukri chat: no profile answer, honest fallback for", q[:80], "->", ans[:40])
            if opts and ans:
                pick = self.nk_pick(ans, opts)
                if not pick:      # the rule's answer isn't one of the choices: let the AI choose from the list itself
                    ai = str(self.ask_ai([{"kind": "radio", "label": q, "options": opts, "required": True}], job).get(0, "") or "")
                    pick = self.nk_pick(ai, opts)
                ans = pick or ""
            if not ans:
                try:
                    (HOME / "logs" / "naukri_chat.html").write_text(page.content())
                except Exception:
                    pass
                progress(jid, "fill", f"Couldn't answer Naukri's question: {q[:100]}")
                return "ready", f"Naukri asked something I can't answer from your profile: \"{q[:120]}\". Answer it in the Job Agent window and press Save.", [q]
            try:
                if opts:
                    picks = [o for o in opts if multi and o.lower() in ans.lower()] or [self.nk_pick(ans, opts)]
                    rows = st["radios"] or st["checks"]
                    for pick in picks:
                        r = next((x for x in rows if x["label"] == pick), None)
                        if r and r.get("id"):     # ids here can hold spaces and dots, so click through the DOM
                            page.evaluate("""([sel, id]) => { const d = document.querySelector(sel); const el = [...d.querySelectorAll('input')].find(i => i.id === id);
                                              if (!el) return; const l = d.querySelector(`label[for="${CSS.escape(id)}"]`); (l || el).click();
                                              if (!el.checked) { el.checked = true; el.dispatchEvent(new Event('change', { bubbles: true })); } }""", [sel, r["id"]])
                        elif st["sels"] and not rows:
                            sid = st["sels"][0]["id"]
                            (page.locator(f'{sel} select[id="{sid}"]') if sid else page.locator(f'{sel} select').first).select_option(label=pick, timeout=4000)
                        else:
                            page.locator(sel).get_by_text(pick, exact=True).last.click(timeout=4000)
                    ans = ", ".join(picks)
                else:
                    box = page.locator(f'{sel} [contenteditable=true], {sel} textarea, {sel} input[type=text], {sel} input[type=number], {sel} input:not([type])').last
                    box.click(timeout=4000)
                    page.keyboard.press("Meta+A")
                    page.keyboard.press("Backspace")
                    page.keyboard.type(ans, delay=25)
                page.wait_for_timeout(500)
                save = page.locator(f"{sel} .sendMsg")
                if not save.count():
                    save = page.locator(sel).locator("button, div, span, a").filter(has_text=re.compile(r"^\s*(save|submit|send|next|continue)\s*$", re.I))
                if save.count():
                    save.last.click(timeout=4000)
                elif not opts:
                    page.keyboard.press("Enter")
                answered.append(f"{q[:70]} → {ans[:40]}")
                progress(jid, "fill", f"Naukri asked: {q[:80]} · answered: {ans[:60]}")
                log("naukri chat:", q[:90], "->", ans[:60])
            except Exception as e:
                log("naukri chat:", str(e)[:150])
                break
            page.wait_for_timeout(1800)
        try:
            (HOME / "logs" / "naukri_chat.html").write_text(page.content())
        except Exception:
            pass
        return "ready", "Naukri's recruiter questions need a look: " + ("answered " + "; ".join(answered)[:250] + ", then " if answered else "") + "it stopped. Finish them in the Job Agent window and press Save.", []

    def naukri_chat_root(self, page):
        """CSS selector of Naukri's apply questionnaire drawer, if it's open."""
        for sel in ('[class*="chatbot_Drawer"]', '[class*="chatbot_"]', '[class*="Chatbot"]', '[id*="chatbot"]'):
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible():
                    return sel
            except Exception:
                pass
        return None

    def belongs(self, page, w):
        """Only a page on the same site as this job's application can confirm it (several jobs share the window)."""
        from urllib.parse import urlparse
        h = lambda u: ".".join((urlparse(u).hostname or "").split(".")[-2:])
        sites = {h(w["job"].get("url", "")), h(w.get("form_url", ""))} - {""}
        return h(page.url) in sites

    def uncheck_follow(self, page):
        """Untick 'Follow <company>', 'stay updated', job-alert and newsletter boxes (LinkedIn, Naukri and others)."""
        try:
            n = page.evaluate(r"""() => {
              const re = /\b(follow|stay updated|keep me updated|get updates|job alerts?|newsletter|subscribe|marketing|promotional|similar jobs)\b/i;
              let n = 0;
              const txt = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
              for (const cb of document.querySelectorAll('input[type=checkbox]')) {
                if (!cb.checked) continue;
                let lab = '';
                if (cb.id) lab = txt(document.querySelector(`label[for="${CSS.escape(cb.id)}"]`));
                if (!lab) lab = txt(cb.closest('label')) || cb.getAttribute('aria-label') || txt(cb.parentElement);
                if (!re.test(lab) || /terms|privacy|consent|agree/i.test(lab)) continue;
                const l = cb.id && document.querySelector(`label[for="${CSS.escape(cb.id)}"]`);
                (l || cb).click();
                if (cb.checked) cb.click();
                n++;
              }
              // custom toggles (Naukri uses styled checkboxes / aria-checked spans)
              for (const el of document.querySelectorAll('[role=checkbox][aria-checked=true]')) {
                const lab = el.getAttribute('aria-label') || txt(el.parentElement);
                if (re.test(lab) && !/terms|privacy|consent|agree/i.test(lab)) { el.click(); n++; }
              }
              return n;
            }""")
            if n:
                log(f"unticked {n} follow/updates box(es) on", page.url[:70])
        except Exception:
            pass


# --------------------------------------------------------------------------------------------
# Worker thread + HTTP server
# --------------------------------------------------------------------------------------------
TASKS = queue.Queue()


def worker():
    b = Browser()
    log("browser worker ready")
    while True:
        try:
            kind, payload, reply = TASKS.get(timeout=3)
        except queue.Empty:
            try:
                b.tick()
            except Exception:
                log(traceback.format_exc())
            continue
        try:
            if kind == "jd":
                reply.put(b.fetch_jd(payload["url"]))
            elif kind == "search":
                reply.put(b.fetch_search(payload["url"]))
            elif kind == "gmail_schedule":
                reply.put(b.gmail_schedule(payload.get("msg_id") or "", payload["when"], payload.get("probe"), payload.get("to") or ""))
            elif kind == "debug":
                reply.put(b.debug_page(payload["url"], payload.get("dump")))
            elif kind == "apply":
                try:
                    b.apply(payload["job"], payload["pdf"])
                finally:
                    journal_done((payload.get("job") or {}).get("id"))
            elif kind == "posts":
                b.search_posts(payload.get("queries") or [], int(payload.get("limit") or 50), payload.get("india_only", True), payload.get("reloc", True), payload.get("gulf", True))
            elif kind == "open":
                pg = b.apply_ctx().new_page(); b._window_state(pg, "normal"); pg.goto(payload["url"]); pg.bring_to_front()
            elif kind == "login":
                ctx = b.apply_ctx()
                for u in ["https://www.linkedin.com/login", "https://www.naukri.com/nlogin/login"]:
                    pg = ctx.new_page(); b._window_state(pg, "normal"); pg.goto(u)
        except Exception as e:
            log(traceback.format_exc())
            if reply:
                reply.put({"ok": False, "error": str(e)[:200]})


import subprocess, shutil

PATHS = os.pathsep.join(["/usr/local/bin", "/opt/homebrew/bin", "/Applications/Docker.app/Contents/Resources/bin", "/usr/bin", "/bin"])
DOCKER = shutil.which("docker", path=PATHS) or "/usr/local/bin/docker"
SYS = {"starting": False, "msg": ""}


def url_ok(u, t=3):
    try:
        with urllib.request.urlopen(u, timeout=t) as r:
            return r.status == 200
    except Exception:
        return False


def docker_ok():
    try:
        return subprocess.run([DOCKER, "info"], capture_output=True, timeout=8, env=dict(os.environ, PATH=PATHS)).returncode == 0
    except Exception:
        return False


SYS_CACHE = {"t": 0, "d": None}


def system_status():
    """Cached for 10s so the dashboard's frequent polling stays instant."""
    if SYS_CACHE["d"] is None or time.time() - SYS_CACHE["t"] > 10:
        SYS_CACHE.update(t=time.time(), d=_system_status())
    return dict(SYS_CACHE["d"], starting=SYS["starting"], msg=SYS["msg"])


def _system_status():
    n8n = url_ok(f"{N8N}/healthz")
    return {"docker": n8n or docker_ok(), "n8n": url_ok(f"{N8N}/healthz"), "renderer": url_ok("http://127.0.0.1:8765/health"),
            "helper": True, "starting": SYS["starting"], "msg": SYS["msg"]}


def start_all():
    """Brings up everything the agent needs: Docker Desktop -> n8n container -> resume renderer."""
    if SYS["starting"]:
        return
    SYS.update(starting=True, msg="Checking services…")
    try:
        (HOME / ".stopped").unlink()   # starting from the dashboard re-enables the background watchdog
    except Exception:
        pass
    env = dict(os.environ, PATH=PATHS)
    try:
        if not docker_ok():
            SYS["msg"] = "Starting Docker Desktop…"
            subprocess.run(["open", "-a", "Docker"], env=env)
            for _ in range(60):
                time.sleep(3)
                if docker_ok():
                    break
        if not url_ok(f"{N8N}/healthz"):
            SYS["msg"] = "Starting n8n…"
            subprocess.run([DOCKER, "start", "n8n"], capture_output=True, env=env, timeout=60)
            for _ in range(40):
                time.sleep(3)
                if url_ok(f"{N8N}/healthz"):
                    break
        if not url_ok("http://127.0.0.1:8765/health"):
            SYS["msg"] = "Starting the resume renderer…"
            uid = str(os.getuid())
            plist = str(Path.home() / "Library/LaunchAgents/com.jobagent.renderer.plist")
            r = subprocess.run(["launchctl", "kickstart", "-k", f"gui/{uid}/com.jobagent.renderer"], capture_output=True)
            if r.returncode != 0:
                subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", plist], capture_output=True)
            for _ in range(10):
                time.sleep(1)
                if url_ok("http://127.0.0.1:8765/health"):
                    break
        st = _system_status()
        SYS_CACHE.update(t=time.time(), d=st)
        down = [k for k in ("docker", "n8n", "renderer") if not st[k]]
        SYS["msg"] = "Everything is running." if not down else "Still down: " + ", ".join(down)
        log("start everything:", SYS["msg"])
    finally:
        SYS["starting"] = False


POSTS_AUTO = HOME / "logs" / "posts_auto.json"
DEFAULT_POST_QUERIES = ['"product manager" hiring email', '"product owner" hiring email', '"program manager" hiring email',
                        '"business analyst" hiring email', '"associate product manager" hiring']


def auto_cfg():
    try:
        c = json.loads(POSTS_AUTO.read_text())
    except Exception:
        c = {}
    c.setdefault("enabled", True)
    c.setdefault("queries", DEFAULT_POST_QUERIES)
    c.setdefault("india_only", True)
    c.setdefault("gulf", True)
    c.setdefault("reloc", True)
    c.setdefault("remote", True)
    c.setdefault("last_run", 0)
    return c


def auto_save(**kv):
    c = auto_cfg()
    c.update(kv)
    POSTS_AUTO.write_text(json.dumps(c, ensure_ascii=False))
    return c


def posts_scheduler():
    """Recruiter-post search every hour, 8 AM - 10 PM, skipped while an application is running."""
    while True:
        time.sleep(60)
        try:
            c = auto_cfg()
            hr = time.localtime().tm_hour
            # while auto-pilot is on it searches around the clock (it keeps working until you stop it); otherwise 8 AM - 10 PM
            # auto-pilot out of posts: look again after 20 minutes instead of waiting the full hour
            ap_on = ap_cfg().get("enabled")
            idle = ap_on and str(AP.get("msg") or "").startswith("All current recruiter posts are done")
            # auto-pilot first emails every recruiter already in the list; only when none are left does it look for new posts
            # (a search you start yourself always runs)
            if ap_on and not idle:
                continue
            if not c["enabled"] or not (8 <= hr < 22 or ap_on) or time.time() - c["last_run"] < (600 if idle else 3600):
                continue
            busy = STATE.get("posts_running") or TASKS.qsize() or any(
                v["state"] == "running" and k not in ("hunt", "posts") for k, v in PROGRESS.items())
            if busy:
                continue
            auto_save(last_run=time.time())
            STATE.update(posts_running=True, posts_stop=False, posts_msg="Hourly search…")
            progress("posts", "search", "Hourly search of fresh LinkedIn posts")
            TASKS.put(("posts", {"queries": c["queries"], "limit": 50, "india_only": c["india_only"], "reloc": c["reloc"], "gulf": c.get("gulf", True)}, None))
            log("hourly recruiter-post search started")
        except Exception as e:
            log("posts scheduler:", e)


AI_LIMIT_RE = re.compile(r"AI limit|AI is busy|free AI|rate limit|tokens per|too many requests", re.I)
RESUME = {}     # job id -> {"tries": n, "at": when it resumes}


def resume_stuck():
    """Drafts that stopped partway ("Tailoring…" with nothing happening for 15 minutes, e.g. cut off by a restart):
    picked up again by themselves, one at a time, up to 3 times. Auto-pilot's ones are sent as usual, yours end as a draft."""
    if ap_busy():
        return
    now = time.time()
    jobs = {str(j.get("id")): j for j in (jobs_cached().get("jobs") or [])}
    for it in rec_load(300):
        if it.get("status") != "tailoring":
            continue
        ids = [v.get("job_id") for v in (it.get("apps") or {}).values() if v.get("state") == "tailoring"] or [it.get("job_id")]
        for jid in [str(x) for x in ids if x]:
            p = PROGRESS.get(jid) or {}
            last = float(((p.get("events") or [{}])[-1]).get("t") or p.get("updated") or 0)
            if p.get("state") in ("done", "error") or (p.get("state") == "running" and now - last < 900):
                continue      # finished (the list catches up), stopped on the AI limit (resumed separately), or still working
            r = RESUME.setdefault(jid, {"tries": 0, "at": 0, "for": 0})
            if r["tries"] >= 3 or now - r.get("stuck_at", 0) < 900:
                continue
            job = jobs.get(jid)
            if not job or job.get("status") in ("Applied", "Skipped", "Saved for later", "Below bar"):
                continue
            to = it.get("email_used") or (it.get("emails") or [""])[0]
            if to and ap_already_sent(to, job.get("role") or ""):
                rec_update({"key": it["key"]}, status="applied")
                continue
            r["stuck_at"] = now
            with REC_LOCK, db() as c:   # the "second try after 40 minutes" step must not start it a second time
                c.execute("update autopilot_log set result='retry2' where job_id=? and result in ('started','retried')", (jid,))
            resume_job(jid, job, auto=True, why="Picking this up again: it stopped partway (cut off by a restart or an error)")
            return


def ai_resumer():
    """A job that stopped because the free AI ran out picks up again by itself once the limit resets (up to 4 times)."""
    n = 0
    while True:
        time.sleep(20)
        n += 1
        if n % 3 == 0:
            try:
                resume_stuck()
            except Exception as e:
                log("stuck drafts:", e)
        try:
            now = time.time()
            for jid, p in list(PROGRESS.items()):
                if jid in ("hunt", "posts", "pending") or p.get("state") != "error":
                    RESUME.pop(jid, None) if p.get("state") == "done" else None
                    continue
                last = ((p.get("events") or [{}])[-1]).get("text", "")
                if not AI_LIMIT_RE.search(last):
                    continue
                r = RESUME.setdefault(jid, {"tries": 0, "at": 0, "for": 0})
                if r["for"] != p.get("updated"):          # a new stop: work out when the limit resets
                    m = re.search(r"(\d{1,2}):(\d{2})(?::(\d{2}))?\s*IST", last)
                    if m:
                        lt = time.localtime()
                        at = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), 0, 0, -1)) + 30
                        if at < now - 6 * 3600:
                            at += 86400
                    else:
                        at = now + 600
                    r.update(at=max(at, now + 30), **{"for": p.get("updated")})
                    p["resume_at"] = r["at"] if r["tries"] < 4 else 0
                    PROG_DIRTY.set()
                if r["tries"] >= 4 or now < r["at"]:
                    continue
                if ap_cfg().get("enabled") and str((AP.get("cur") or {}).get("id") or "") == jid:
                    continue                               # auto-pilot is already retrying this one itself
                if ap_busy():
                    continue
                job = next((x for x in (jobs_cached(True).get("jobs") or []) if str(x.get("id")) == jid), {})
                if not job or job.get("status") in ("Applied", "Saved for later", "Skipped", "Below bar"):
                    RESUME.pop(jid, None)
                    continue
                resume_job(jid, job, auto=True)
        except Exception as e:
            log("ai resumer:", e)


def resume_job(jid, job=None, auto=False, why=""):
    """Pick a stopped application up again (keeps whether auto-pilot was sending it)."""
    jid = str(jid)
    r = RESUME.setdefault(jid, {"tries": 0, "at": 0, "for": 0})
    r["tries"] += 1
    try:   # clear the old "Applying" mark, or the co-pilot refuses with "already being prepared"
        post_n8n("hunt-set", {"id": jid, "status": "Sent"}, timeout=30)
    except Exception:
        pass
    with REC_LOCK, db() as c:
        by_ap = c.execute("select 1 from autopilot_log where job_id=? and result in ('started','retry2','retried') limit 1", (jid,)).fetchone()
    if by_ap:
        AP["send"].add(jid)
    if jid in PROGRESS:
        PROGRESS[jid]["resume_at"] = 0
    progress(jid, "read", why or ("Resuming by itself now that the free AI limit has reset" if auto else "Resuming (you pressed Resume)"))
    apply_job(jid)
    log(f"resume: {jid} ({'automatic' if auto else 'by you'}, try {r['tries']})")


def sent_watcher():
    """Recruiter-email jobs waiting for you: once the email shows up in Gmail Sent, mark the job applied."""
    while True:
        time.sleep(180)
        try:
            ap_check_scheduled()
        except Exception as e:
            log("scheduled check:", e)
        try:
            for j in (JOBS["data"].get("jobs") or []):
                if j.get("applyType") == "email" and j.get("status") in ("Ready for review", "Needs you") and j.get("email"):
                    r = post_n8n("hunt-sent", {"email": j["email"]}, timeout=40)
                    if r.get("sent"):
                        report({"id": j["id"], "company": j.get("company"), "role": j.get("role"), "url": j.get("link"),
                                "applyType": "email"}, "applied", f"Your email to {j['email']} was sent.")
                        rec_update({"job_id": j["id"]}, status="applied")
                        JOBS["t"] = 0
        except Exception as e:
            log("sent watcher:", e)


BATCH = {"running": False, "stop": False, "total": 0, "done": 0, "applied": 0, "current": "", "msg": "", "auto": set()}
NAUKRI_BATCH_STATUSES = ("Sent", "Match", "Ready for review")


def naukri_batch_list():
    js = [j for j in (jobs_cached(True).get("jobs") or []) if j.get("applyType") == "naukri" and j.get("status") in NAUKRI_BATCH_STATUSES]
    # newest first (fresh listings get read), best fit first within the same day
    js.sort(key=lambda j: -int(j.get("score") or 0) if str(j.get("score") or "").isdigit() else 0)
    js.sort(key=lambda j: str(j.get("found") or "")[:10], reverse=True)
    return js


BATCH_FILE = HOME / "logs" / "naukri_batch.json"


def naukri_batch(todo=None, by_autopilot=False):
    """Apply to every Naukri one-click job in your list, one after another (Naukri's own profile resume, no tailoring)."""
    todo = naukri_batch_list() if todo is None else todo
    left = [j["id"] for j in todo]
    def save_left():
        try:
            BATCH_FILE.write_text(json.dumps({"left": left, "auto": by_autopilot}) if left else "{}")
        except Exception:
            pass
    save_left()
    BATCH.update(running=True, stop=False, total=len(todo), done=0, applied=0, current="", msg=f"Applying to {len(todo)} Naukri one-click jobs")
    log(BATCH["msg"])
    try:
        for j in todo:
            if BATCH["stop"]:
                BATCH["msg"] = "Stopped."
                break
            jid = j["id"]
            BATCH.update(current=f"{j.get('role', '')} · {j.get('company', '')}")
            if by_autopilot:
                AP["cur"] = {"id": jid, "label": f"Naukri one-click: {j.get('role', '')} · {j.get('company', '')}", "t": time.time()}
            BATCH["auto"].add(jid)
            with PROG_LOCK:
                PROGRESS.pop(jid, None)
            progress(jid, "read", "Checking the job and your fit")
            if j.get("status") not in ("Sent", "Match", "Applied"):
                try:   # left marked from an interrupted run: the co-pilot refuses with "already being prepared" otherwise
                    post_n8n("hunt-set", {"id": jid, "status": "Sent"}, timeout=30)
                except Exception:
                    pass
            try:
                send_to_bot("cb:hunt:a:" + jid)
            except Exception as e:      # n8n slow to answer: the job may still start; keep watching it, never drop the batch
                log(f"naukri batch: starting {jid} didn't answer in time ({str(e)[:80]}), watching it anyway")
            t0, st, st0 = time.time(), "", j.get("status", "")
            while time.time() - t0 < 300 and not BATCH["stop"]:
                time.sleep(12)
                try:
                    cur = next((x for x in (jobs_cached(True).get("jobs") or []) if x.get("id") == jid), {})
                except Exception:
                    cur = {}
                st = cur.get("status", "")
                p = PROGRESS.get(jid) or {}
                if p.get("state") in ("done", "error") and time.time() - t0 > 20:
                    break
                if st in ("Applied", "Problem", "Skipped") or (st in ("Ready for review", "Needs you") and st != st0 and time.time() - t0 > 40):
                    break
            BATCH["auto"].discard(jid)
            if jid in left:
                left.remove(jid); save_left()
            BATCH["done"] += 1
            if (PROGRESS.get(jid) or {}).get("state") == "done" and "applied" in json.dumps((PROGRESS.get(jid) or {}).get("events", [])[-2:]).lower() or st == "Applied":
                BATCH["applied"] += 1
                if by_autopilot:
                    ap_log("naukri", j, "", "applied")
            elif by_autopilot:
                last = ((PROGRESS.get(jid) or {}).get("events") or [{}])[-1].get("text", "")
                ap_log("naukri", j, "", "skipped" if "company's own site" in last else "needs you",
                       "company-site job, not one-click" if "company's own site" in last else "")
            BATCH["msg"] = f"{BATCH['done']} of {BATCH['total']} done · {BATCH['applied']} applied"
        else:
            BATCH["msg"] = f"Finished: {BATCH['applied']} of {BATCH['total']} applied. Any that need you are under Your turn."
        log("naukri batch:", BATCH["msg"])
    finally:
        if BATCH["stop"]:
            left.clear(); save_left()
        BATCH.update(running=False, current="")
        JOBS["t"] = 0


# ---------------- auto-pilot: applies and sends by itself (recruiter emails + Naukri one-click, score >= bar) ----------------
AUTOPILOT = HOME / "logs" / "autopilot.json"
AP = {"send": None, "busy": False, "last": "", "msg": "", "cur": None, "next": 0, "wake": threading.Event()}
AP_DAILY_SAFETY_CAP = 300  # only a guard against a runaway loop: auto-pilot otherwise runs until you stop it or the AI runs out
AP_EMAIL_DAILY = 10 ** 6   # no daily limit (you asked for it to run until you stop it); spacing below still applies
AP_HOLD_CAP = 10 ** 6      # no limit on emails prepared outside working hours
AP_GAP = (15, 25)          # seconds between two sent emails: about 3 a minute
AP_PER_MINUTE = 3          # emails scheduled in Gmail per minute (9:00, 9:00, 9:00, 9:01, ...)
AP_TARGET = re.compile(r"product (manager|owner)|business analyst|program(me)? manager|project manager|scrum master|customer success|engagement|implementation|consultant|delivery manager|product analyst|operations manager|account manager|presales|pre-sales|solutions? (consultant|analyst)", re.I)


class _PersistSet(set):
    """Jobs auto-pilot will SEND (not draft): saved to disk so a restart mid-way doesn't turn them into drafts."""
    F = HOME / "logs" / "autopilot_send.json"
    def __init__(self):
        try:
            super().__init__(json.loads(self.F.read_text()))
        except Exception:
            super().__init__()
    def _save(self):
        try:
            self.F.write_text(json.dumps(sorted(self)))
        except Exception:
            pass
    def add(self, x):
        super().add(str(x)); self._save()
    def discard(self, x):
        super().discard(str(x)); self._save()


AP["send"] = _PersistSet()
try:
    AP["cur"] = json.loads((HOME / "logs" / "autopilot.json").read_text()).get("cur")
except Exception:
    pass


def freshers_only(text):
    """Openings only for interns / freshers / trainees: "for freshers and experienced professionals" is not one of them."""
    t = text or ""
    return bool(AP_NOT_FOR_YOU.search(t)) and not re.search(r"\bexperienced\b|\bsenior\b|\blead\b|\b([3-9]|1\d)\s*\+?\s*(-|–|to)?\s*\d*\s*(yrs?|years)", t, re.I)


# aggregator / "career-information" posts that say they aren't a real opening: sending a resume there only hands it to a stranger
NOT_A_JOB_RE = re.compile(r"not an official .{0,40}(recruitment|hiring|job|announcement|post)|independently prepared|career[- ]information post|"
                          r"verify (the )?(vacanc|openings|jobs).{0,40}official (careers?|website|portal)|for information(al)? purposes? only", re.I)


AP_NOT_FOR_YOU = re.compile(r"\b(intern|internship|trainee|fresher|freshers|apprentice|graduate trainee|entry[- ]level)\b", re.I)


def ap_role_ok(role):
    """Auto-pilot only writes for your target roles, and never for intern / fresher openings."""
    return bool(AP_TARGET.search(role or "")) and not AP_NOT_FOR_YOU.search(role or "")


def post_role_ok(text, role):
    if deal_note(text):
        return False
    """The role must really be what the post is hiring for: named in its text, not just in hashtags or the search phrase."""
    t = re.sub(r"#\w+", " ", text or "")
    words = [w for w in re.split(r"\W+", (role or "").lower()) if len(w) > 2 and w not in ("senior", "junior", "lead", "the")]
    if not words:
        return False
    rx = r"\b" + r"\W+".join(map(re.escape, words)) + r"s?\b"
    # near the top (where the opening is named) or on a "Role / Position / Title:" line
    return bool(re.search(rx, t[:450], re.I) or re.search(r"(?im)^\W*(role|position|title|designation|opening|job title|hiring for)\b[^\n]{0,15}[:\-–][^\n]*" + rx, t))


GENERIC_MAIL = {"hr", "hrd", "hrm", "hrteam", "hi", "hello", "hey", "careers", "career", "jobs", "job", "hiring", "hire", "recruit", "recruiter",
                "recruiters", "recruitment", "recruiting", "talent", "ta", "talentacquisition", "acquisition", "info", "contact", "admin", "team",
                "resume", "resumes", "cv", "cvs", "apply", "application", "applications", "office", "support", "mail", "email", "people",
                "peopleops", "staffing", "placement", "placements", "connect", "enquiry", "enquiries", "inquiry", "work", "workwithus", "joinus",
                "join", "opportunities", "opportunity", "openings", "sales", "noreply", "no", "reply", "humanresources", "human", "resources",
                "business", "bd", "ops", "operations", "accounts", "account", "manager", "head", "lead", "global", "india", "corp", "services"}
NAME_STOP = {"mr", "mrs", "ms", "miss", "dr", "er", "ca", "adv", "prof", "hr"}


def _poster_first(poster, company=""):
    """First name of the person who posted, or "" when the poster is a company page or unclear."""
    p = re.sub(r"[^A-Za-z .'-]", " ", str(poster or "")).strip()
    words = [w for w in re.split(r"[\s.]+", p) if w and w.lower().strip("'-") not in NAME_STOP]
    if len(words) < 2:   # a single word is usually a company page ("Skillventory"), not a person
        return ""
    comp = re.sub(r"[^a-z]", "", str(company or "").lower())
    if comp and re.sub(r"[^a-z]", "", p.lower()).startswith(comp[:6]):
        return ""
    w = words[0].strip("'-")
    return w[:1].upper() + w[1:].lower() if len(w) >= 2 else ""


def greet_name(email, poster="", company=""):
    """Who to say "Hi" to: the person's name from the email address (anjali.rajput@ -> Anjali).
    A generic address (hr@, hi@, careers@, talent.acquisition@...) or one with no readable name gives "" -> "Dear Hiring Team,".
    The poster's name is only used to spell a run-together address properly (anjalirajput@ / arajput@ -> Anjali)."""
    local = str(email or "").split("@")[0].lower()
    comp = re.sub(r"[^a-z]", "", str(company or "").lower())
    toks = [t for t in re.split(r"[._+\-]+", re.sub(r"\d+", "", local)) if t]
    pf = _poster_first(poster, company)
    def generic(t):
        return (t in GENERIC_MAIL or (comp and (t == comp or (len(t) > 4 and (t in comp or comp in t))))
                or any(t.endswith(g) and len(t) - len(g) >= 2 and g in ("hr", "careers", "jobs", "hiring", "talent", "recruitment", "team") for g in GENERIC_MAIL)
                or any(t.startswith(g) and len(t) - len(g) >= 2 and g in ("hr", "careers", "jobs", "hiring", "talent", "recruitment", "info") for g in GENERIC_MAIL))
    names = [t for t in toks if len(t) >= 3 and t.isalpha() and not generic(t)]
    if names:
        t = names[0]
        last = (re.split(r"\s+", str(poster or "").strip())[-1:] or [""])[0].lower()
        if pf and len(toks) == 1 and (t.startswith(pf.lower()) or (len(last) >= 3 and t.endswith(last) and t != last)):
            return pf          # "anjalirajput@" or "arajput@": the poster's own name spelled out properly
        if len(toks) == 1 and t != (pf or "").lower() and len(t) > 9:
            return ""          # one long run-together word that isn't the poster's name: can't tell where the name ends
        if not re.search(r"[aeiouy]", t):
            return ""          # initials / consonant strings ("pks@") aren't a name
        return t[:1].upper() + t[1:]
    return ""


def poster_of(job):
    """The LinkedIn poster's name for a recruiter-post job (from the saved post)."""
    if job.get("recruiter"):
        return job["recruiter"]
    jid = str(job.get("id") or "")
    for r in rec_load(400):
        apps = r.get("apps") or {}
        if r.get("job_id") == jid or any((a or {}).get("job_id") == jid for a in apps.values()):
            return r.get("name") or ""
    return ""


def rec_text_for(email):
    for r in rec_load(400):
        if email in (r.get("emails") or []):
            return r.get("text") or ""
    return ""


def ap_cfg():
    try:
        c = json.loads(AUTOPILOT.read_text())
    except Exception:
        c = {}
    c.setdefault("enabled", False)
    c.setdefault("min_score", 75)          # Naukri one-click bar
    c.setdefault("email_min_score", 0)     # recruiter emails: sent whatever the fit score (your choice)
    c.setdefault("do_email", True)         # what auto-pilot handles: chosen each time you turn it on
    c.setdefault("do_naukri", True)
    c.setdefault("summary", True)
    c.setdefault("summary_sent", "")
    return c


def ap_save(**kw):
    c = ap_cfg()
    c.update(kw)
    AUTOPILOT.write_text(json.dumps(c, indent=1))
    return c


def ap_log(kind, job, to, result, note=""):
    with REC_LOCK, db() as c:
        c.execute("create table if not exists autopilot_log (at text, kind text, job_id text, role text, company text, email text, result text, note text)")
        c.execute("insert into autopilot_log values (?,?,?,?,?,?,?,?)", (time.strftime("%Y-%m-%d %H:%M"), kind, str(job.get("id", "")),
                  job.get("role", ""), job.get("company", ""), to or "", result, note))


def ap_today(day=None):
    day = day or time.strftime("%Y-%m-%d")
    with REC_LOCK, db() as c:
        c.execute("create table if not exists autopilot_log (at text, kind text, job_id text, role text, company text, email text, result text, note text)")
        rows = c.execute("select at, kind, job_id, role, company, email, result, note from autopilot_log where at like ? order by at", (day + "%",)).fetchall()
    return [dict(zip(("at", "kind", "job_id", "role", "company", "email", "result", "note"), r)) for r in rows]


def ap_in_hours():
    return 9 <= time.localtime().tm_hour < 20


def _hold_table(c):
    c.execute("create table if not exists ap_hold (draft_id text primary key, job_id text, email text, role text, company text,"
              " created text, state text default 'waiting', tries integer default 0, note text default '')")
    for col in ("send_at", "msg_id"):
        try:
            c.execute(f"alter table ap_hold add column {col} text default ''")
        except Exception:
            pass


def ap_hold_add(draft_id, job, to):
    with REC_LOCK, db() as c:
        _hold_table(c)
        c.execute("insert or replace into ap_hold (draft_id, job_id, email, role, company, created) values (?,?,?,?,?,?)",
                  (str(draft_id), str(job.get("id") or ""), to, job.get("role") or "", job.get("company") or "", time.strftime("%Y-%m-%d %H:%M")))


def ap_held_count():
    with REC_LOCK, db() as c:
        _hold_table(c)
        return c.execute("select count(*) from ap_hold where state in ('waiting', 'gmail-scheduled')").fetchone()[0]


def ap_next_slot():
    """Next free morning slot: 3 emails at 9:00, the next 3 at 9:01, and so on."""
    lt = time.localtime()
    day = time.strftime("%Y-%m-%d", lt) if lt.tm_hour < 9 else time.strftime("%Y-%m-%d", time.localtime(time.time() + 86400))
    with REC_LOCK, db() as c:
        _hold_table(c)
        n = c.execute("select count(*) from ap_hold where state='gmail-scheduled' and send_at like ?", (day + "%",)).fetchone()[0]
    mins = 9 * 60 + n // AP_PER_MINUTE
    return f"{day} {mins // 60:02d}:{mins % 60:02d}"


SCHED_LOCK = threading.Lock()


def ap_check_scheduled():
    """Emails Gmail sends by itself: once their time has passed, confirm in Gmail Sent and record them as applied."""
    if not SCHED_LOCK.acquire(blocking=False):
        return
    try:
        _ap_check_scheduled()
    finally:
        SCHED_LOCK.release()


def _ap_check_scheduled():
    now = time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() - 300))
    with REC_LOCK, db() as c:
        _hold_table(c)
        rows = c.execute("select draft_id, job_id, email, role, company, send_at from ap_hold where state='gmail-scheduled' and send_at <= ? order by send_at limit 6", (now,)).fetchall()
    for did, jid, to, role, company, at in rows:
        job = {"id": jid, "role": role, "company": company}
        try:
            sent = post_n8n("hunt-sent", {"email": to}, timeout=40).get("sent")
        except Exception:
            continue
        if sent:
            _hold_set(did, state="sent")
            rec_update({"job_id": jid}, status="applied")
            ap_log("email", job, to, "sent", f"sent by Gmail's Schedule send ({at[-5:]})")
            report(job, "applied", f"Gmail sent your scheduled email to {to} at {at[-5:]} with your tailored resume (you're CC'd).")
        elif time.time() - time.mktime(time.strptime(at, "%Y-%m-%d %H:%M")) > 3 * 3600:
            _hold_set(did, state="cancelled")
            ap_log("email", job, to, "failed", "the scheduled email isn't in Gmail Sent (cancelled in Gmail?)")


def _hold_set(draft_id, **kw):
    with REC_LOCK, db() as c:
        _hold_table(c)
        for k, v in kw.items():
            c.execute(f"update ap_hold set {k}=? where draft_id=?", (v, draft_id))


def ap_last_send_t():
    if AP.get("last_send"):
        return AP["last_send"]
    with REC_LOCK, db() as c:
        row = c.execute("select max(at) from autopilot_log where result='sent' and kind='email'").fetchone()
    try:
        AP["last_send"] = time.mktime(time.strptime(row[0], "%Y-%m-%d %H:%M"))
    except Exception:
        AP["last_send"] = 0
    return AP["last_send"]


def ap_mark_sent_now():
    AP["last_send"] = time.time()
    AP["gap"] = random.randint(*AP_GAP)


def ap_pace_wait():
    gap = AP.get("gap") or AP.setdefault("gap", random.randint(*AP_GAP))
    return max(0, ap_last_send_t() + gap - time.time())


def ap_send_held():
    """Sends the oldest email held overnight (a Gmail draft). Returns True when it did something this tick."""
    with REC_LOCK, db() as c:
        _hold_table(c)
        row = c.execute("select draft_id, job_id, email, role, company, tries from ap_hold where state='waiting' order by created limit 1").fetchone()
        left = c.execute("select count(*) from ap_hold where state='waiting'").fetchone()[0]
    if not row:
        return False
    did, jid, to, role, company, tries = row
    job = {"id": jid, "role": role, "company": company}
    sk = skip_company_note(company, rec_text_for(to), [to])
    if sk:      # a held draft for a company you can't apply to now: never sent (the draft stays in Gmail Drafts)
        _hold_set(did, state="cancelled", note=sk)
        ap_log("email", job, to, "skipped", sk)
        rec_update({"job_id": jid}, status="dismissed", auto_note=sk)
        return True
    wait = ap_pace_wait()
    if wait > 0:
        AP["msg"] = f"Sending the {left} email(s) prepared outside working hours, a few minutes apart: next around " + time.strftime("%H:%M", time.localtime(time.time() + wait))
        return True
    AP["msg"] = f"Sending the email prepared outside working hours to {to}"
    try:
        r = post_n8n("hunt-send-draft", {"id": did}, timeout=90)
    except urllib.error.HTTPError as e:
        try:
            r = json.loads(e.read().decode() or "{}")
        except Exception:
            r = {}
        r = {"ok": False, "error": str(r.get("error") or f"HTTP {e.code}")}
    except Exception as e:
        r = {"ok": False, "error": str(e)[:150]}
    if r.get("ok") and r.get("sent"):
        _hold_set(did, state="sent")
        ap_mark_sent_now()
        rec_update({"job_id": jid}, status="applied")
        ap_log("email", job, to, "sent", "prepared outside working hours, sent in the morning")
        report(job, "applied", f"Auto-pilot emailed {to} with your tailored resume (prepared outside working hours, sent at {time.strftime('%H:%M')}; you're CC'd).")
        log(f"auto-pilot: sent the held email to {to} ({role})")
        return True
    err = str(r.get("error") or "")
    if re.search(r"404|not ?found|requested entity", err, re.I):
        # the draft is gone: you sent or deleted it yourself
        try:
            mine = post_n8n("hunt-sent", {"email": to}, timeout=40).get("sent")
        except Exception:
            mine = False
        _hold_set(did, state="sent-by-you" if mine else "cancelled")
        if mine:
            rec_update({"job_id": jid}, status="applied")
            ap_log("email", job, to, "sent", "you sent the draft yourself")
        else:
            ap_log("email", job, to, "skipped", "you deleted the prepared draft")
        return True
    _hold_set(did, tries=tries + 1, note=err[:200])
    if tries + 1 >= 3:
        _hold_set(did, state="failed")
        ap_log("email", job, to, "failed", "held draft couldn't be sent: " + err[:120])
    log(f"auto-pilot: held email to {to} not sent yet ({err[:100]})")
    AP["msg"] = f"Couldn't send the email prepared for {to} yet; trying again shortly."
    return True


def ap_summary_rows(day=None):
    """One line per application for the daily email: only its final outcome (sent / skipped / failed / in progress),
    not every step it went through ("started", "retried", ...)."""
    rank = {"sent": 4, "applied": 4, "skipped": 3, "failed": 2, "scheduled for 9 AM": 1}
    out = {}
    for r in ap_today(day):
        key = r["job_id"] or f"{(r['email'] or '').lower()}|{(r['role'] or '').lower()}"
        res = ("sent" if r["result"] in ("sent", "applied") else r["result"] if r["result"] in ("skipped", "failed")
               else "scheduled for 9 AM" if r["result"] == "scheduled" else "in progress")
        prev = out.get(key)
        if prev is None or rank.get(res, 0) >= rank.get(prev["result"], 0):
            keep_note = r["note"] if res in ("skipped", "failed") else ""
            out[key] = dict(r, result=res, note=keep_note, company=r["company"] or (prev or {}).get("company", ""))
    return sorted(out.values(), key=lambda r: r["at"])


def ap_already_sent(email, role):
    with REC_LOCK, db() as c:
        c.execute("create table if not exists autopilot_log (at text, kind text, job_id text, role text, company text, email text, result text, note text)")
        _hold_table(c)
        if c.execute("select 1 from ap_hold where lower(email)=? and state in ('waiting','gmail-scheduled')", (email.lower(),)).fetchone():
            return True
        return c.execute("select 1 from autopilot_log where lower(email)=? and lower(role)=? and result in ('sent','scheduled') and at >= ?",
                         (email.lower(), role.lower(), time.strftime("%Y-%m-%d", time.localtime(time.time() - 30 * 86400)))).fetchone() is not None


def ap_busy():
    now = time.time()
    def recent(v):
        ev = (v.get("events") or [{}])[-1]
        return now - float(ev.get("t") or 0) < 600   # a job page you're still on keeps "running"; only fresh activity counts
    # a recruiter-post search running in the background no longer holds auto-pilot up: it works on the posts it already has
    return bool(BATCH["running"] or any(
        v.get("state") == "running" and k not in ("hunt", "posts") and recent(v) for k, v in PROGRESS.items()))


def ap_current():
    """What auto-pilot is doing right now (the job and its live step), or the last thing it finished."""
    c = AP.get("cur")
    if not c:
        return None
    out = {"label": c.get("label", ""), "id": c.get("id") or "", "since": c.get("t", 0), "step": c.get("step", ""), "state": c.get("state") or "running", "steps": []}
    p = PROGRESS.get(str(c.get("id") or "")) if c.get("id") else None
    if p:
        ev = p.get("events") or []
        out.update(state=p.get("state", "running"), step=(ev[-1]["text"] if ev else out["step"]), steps=[e["text"] for e in ev[-6:]])
    elif out["state"] == "running" and time.time() - float(c.get("t") or 0) > 900:
        out.update(state="error", step="No activity for 15+ minutes (lost in a restart). It will be retried.")
    return out


def ap_tried():
    with REC_LOCK, db() as c:
        c.execute("create table if not exists autopilot_log (at text, kind text, job_id text, role text, company text, email text, result text, note text)")
        return {r[0] for r in c.execute("select job_id from autopilot_log")}


AP_MAX_POST_AGE_H = 15 * 24


def post_age_h(it):
    """How old the recruiter's post is now, in hours (its age when found + time since)."""
    m = re.search(r"(\d+)\s*(mo|m|h|d|w|y)", str(it.get("age") or ""), re.I)
    unit = {"m": 1 / 60, "h": 1, "d": 24, "w": 168, "mo": 720, "y": 8760}
    at_find = int(m.group(1)) * unit.get(m.group(2).lower(), 24) if m else 24
    try:
        since = (time.time() - time.mktime(time.strptime(str(it.get("found"))[:16], "%Y-%m-%d %H:%M"))) / 3600
    except Exception:
        since = 24
    return at_find + max(0.0, since)


def post_blocks(text, emails):
    """A post listing several openings, each followed by its own email: {email: the lines for that opening}.
    Empty when the post is about one job (or the emails don't each come with a role)."""
    emails = [e.lower() for e in (emails or [])]
    if len(emails) < 2:
        return {}
    lines = (text or "").splitlines()
    out, start = {}, 0
    for i, ln in enumerate(lines):
        low = ln.lower()
        hit = [e for e in emails if e in low]
        if not hit:
            continue
        block = "\n".join(lines[start:i + 1]).strip()
        for e in hit:
            out.setdefault(e, block)
        start = i + 1
    good = {e: b for e, b in out.items() if len(b) < 900 and opening_of(b)[0]}
    return good if len(good) >= 2 else {}


def opening_of(block):
    """(role, company) from the line just above an email in a many-openings post,
    e.g. "5. Business Analyst | Amantya Technologies | Gurgaon | 6+ yrs" -> ("Business Analyst", "Amantya Technologies")."""
    lines = [l.strip() for l in (block or "").splitlines() if l.strip() and "@" not in l]
    if not lines:
        return "", ""
    line = re.sub(r"^[^A-Za-z]+", "", lines[-1])          # numbering, keycap digits, emoji
    line = re.sub(r"^(role|position|opening|job)\s*[:\-–]\s*", "", line, flags=re.I)
    parts = [x.strip() for x in re.split(r"\s+[|•]\s+|\s*\|\s*", line) if x.strip()]
    if not parts:
        return "", ""
    role = re.sub(r"\s*[\(\[].*$", "", parts[0]).strip(" -–:")[:70]
    if not ROLE_NOUN.search(norm(role)) and not AP_TARGET.search(role):
        return "", ""
    company = ""
    for x in parts[1:3]:
        if not re.search(r"\d|remote|onsite|hybrid|india|yrs|years|immediate|\b(bangalore|bengaluru|gurgaon|gurugram|noida|pune|mumbai|hyderabad|chennai|delhi|kochi)\b", x, re.I):
            company = x[:40]
            break
    return role, company


def ap_digest(it, blocks, c):
    """Auto-pilot on a many-openings post: the next email not yet handled. True when an application started."""
    done = set(it.get("ap_done") or [])
    head = "\n".join((it.get("text") or "").splitlines()[:2])
    for to in [e for e in it.get("emails") or [] if e in blocks and e not in done]:
        done.add(to)
        rec_update({"key": it["key"]}, ap_done=sorted(done))
        block = blocks[to]
        role, company = opening_of(block)
        ucat = it.get("category") if it.get("category_user") and it.get("category") not in ("", "Other") else ""
        if ucat and canon_category(role) != ucat:
            ap_log("email", {"id": "", "role": role, "company": company}, to, "skipped", f"not in the category you chose ({ucat})")
            continue
        role = tidy_role(role) or role
        company = company or company_in_post(block, [to])
        job = {"id": "", "role": role, "company": company}
        if not role or not ap_role_ok(role) or freshers_only(block):
            ap_log("email", job, to, "skipped", "role outside your target roles" if role else "couldn't tell which role this email is for")
            continue
        if deal_note(block):
            ap_log("email", job, to, "skipped", deal_note(block))
            continue
        if skip_company_note(company, block, [to]):
            ap_log("email", job, to, "skipped", skip_company_note(company, block, [to]))
            continue
        if ap_already_sent(to, role):
            continue
        AP["msg"] = f"Scoring {role} at {company or to} (post from {it.get('name') or 'a recruiter'}, {len(done)} of {len(blocks)})"
        AP["cur"] = {"id": "", "label": f"Email: {role} · {to}", "t": time.time(), "step": "Reading the opening and scoring your fit"}
        sub = dict(it, text=f"{head}\n\n{block}")
        r = start_post_application(sub, {"email": to, "role": role, "company": company, "single": False},
                                   min_score=c["email_min_score"] if c["email_min_score"] > 0 else None, auto_send=True)
        if r.get("skipped"):
            ap_log("email", dict(job, id=r.get("id")), to, "skipped", f"score {r.get('score')} under {c['min_score']}")
            continue
        if r.get("ok"):
            ap_log("email", dict(job, id=r.get("id")), to, "started")
            AP["cur"] = dict(AP["cur"] or {}, id=r.get("id"), step="")
            AP["last"] = f"{role} · {to}"
            log(f"auto-pilot: applying by email to {to} ({role}; opening {len(done)} of {len(blocks)} in one post)")
            return True
        ap_log("email", job, to, "failed", "couldn't read this opening as a job")
    rec_update({"key": it["key"]}, ap_checked=True,
               **({"ap_note": "none of its openings match your target roles"} if it.get("status") == "new" else {}))
    return False


LEARNED_FILE = HOME / "logs" / "learned_filters.json"
# everyday words that turn up in rejected titles but say nothing about the job being wrong for you: never learned
LEARN_COMMON = set("software full time stack developer developers engineer engineers architect account accounts integration integrations "
                   "solution solutions marketing pharma crm java sales digital enterprise domain insurance banking finance financial "
                   "health healthcare life sciences customer services service system systems technical platform cloud remote hybrid "
                   "india global new urgent immediate experienced exciting opportunity opportunities based".split())
ROLE_GENERIC = set("business analyst analysts manager managers product owner senior junior lead sr jr associate project program programme "
                   "consultant consultants functional technical team head the and for of with role roles hiring specialist executive "
                   "principal staff assistant ii iii data ai digital it agile scrum master delivery operations customer success".split())


LEARN_CACHE = {"t": 0, "v": None}


def learned_blocked():
    """learn_filters(), recomputed at most every 10 minutes (it reads every saved post)."""
    if LEARN_CACHE["v"] is None or time.time() - LEARN_CACHE["t"] > 600:
        LEARN_CACHE.update(v=learn_filters(), t=time.time())
    return LEARN_CACHE["v"]


def learn_filters():
    """Areas you've turned down: from roles the co-pilot refused (\"centres on Salesforce\") and words that keep showing up in the titles of
    posts you dismissed yourself but never in ones you applied to. Saved to logs/learned_filters.json; its "always_block" and
    "never_block" lists are yours to edit."""
    try:
        old = json.loads(LEARNED_FILE.read_text())
    except Exception:
        old = {}
    words = lambda t: set(re.findall(r"[a-z][a-z0-9+#]{2,}", (t or "").lower())) - ROLE_GENERIC
    refused = collections.Counter()
    with REC_LOCK, db() as c:
        for (note,) in c.execute("select note from autopilot_log where note like '%centres on \"%'"):
            m = re.search(r'centres on "([^"]+)"', note or "")
            if m:
                refused.update(words(m.group(1)))
        rows = c.execute("select data, status from recruiters").fetchall()
    rej, ok = collections.Counter(), collections.Counter()
    for d, st in rows:
        it = json.loads(d)
        titles = " ".join(roles_in_post(it.get("text") or "")[:2])
        if st == "dismissed" and not it.get("auto_note") and not it.get("ap_note"):
            rej.update(words(titles))
        elif st in ("applied", "scheduled", "draft"):
            ok.update(words(titles))
    learned = sorted(({w for w, n in refused.items()} | {w for w, n in rej.items() if n >= 2 and ok[w] * 2 < n}) - LEARN_COMMON)
    never = set(old.get("never_block") or [])
    seed = ["servicenow", "o9", "redwood", "flexcube", "quadient", "yonder", "teradata", "snowflake", "guidewire", "veeva", "salesforce", "sap"]
    out = {"blocked": sorted(set(learned) - never), "always_block": old.get("always_block") or seed, "never_block": sorted(never),
           "learned_at": time.strftime("%Y-%m-%d %H:%M"),
           "how": "blocked = learned from your rejections; add your own to always_block, and anything wrongly learned to never_block"}
    try:
        LEARNED_FILE.write_text(json.dumps(out, indent=1))
    except Exception:
        pass
    return set(out["blocked"]) | {w.lower() for w in out["always_block"]}


CATEGORIES = ["Associate Product Manager", "Product Owner", "Product Manager", "Business Analyst", "Program Manager",
              "Project Manager", "Scrum Master / Delivery", "Consultant / Customer Success", "Other"]


def canon_category(*texts):
    """One fixed category per kind of role (so "AI Product Manager", "Group Product Manager" and "PRODUCT OWNER"
    don't each become their own): the first text that names a known role family decides."""
    for t in texts:
        l = (t or "").lower()
        if not l.strip():
            continue
        if re.search(r"associate product manager|\bapm\b", l): return "Associate Product Manager"
        if re.search(r"product owner|\bpo\b", l): return "Product Owner"
        if re.search(r"product manag", l): return "Product Manager"
        if re.search(r"business (systems? )?analyst|\bba\b|business analysis|product analyst|process analyst|functional analyst", l): return "Business Analyst"
        if re.search(r"program(me)? manag|\btpm\b|\bpmo\b", l): return "Program Manager"
        if re.search(r"project manag|project lead|project coordinator", l): return "Project Manager"
        if re.search(r"scrum master|delivery manag|delivery lead|agile coach|agile delivery|release train", l): return "Scrum Master / Delivery"
        if re.search(r"consultant|customer success|implementation|engagement manag|account manag|presales|pre-sales", l): return "Consultant / Customer Success"
    return ""


CAT_TITLE = {"Scrum Master / Delivery": "Scrum Master", "Consultant / Customer Success": "Consultant"}


def listed_families():
    """The role families of your own search list ("product manager" hiring email -> Product Manager, ...)."""
    fam = []
    for q in auto_cfg().get("queries") or []:
        m = re.findall(r'"([^"]+)"', q)
        c = canon_category(m[0] if m else q)
        if c and c not in fam:
            fam.append(c)
    return fam or ["Associate Product Manager", "Product Owner", "Product Manager", "Business Analyst", "Program Manager"]


def pick_role(it, roles):
    """The role to apply for: the category you chose in the dashboard wins; otherwise one of your own listed roles
    (Product Manager, Product Owner, Program Manager, Business Analyst, APM) before close roles like Project Manager."""
    cat = it.get("category") or ""
    if it.get("category_user") and cat and cat != "Other":
        same = [r for r in roles if canon_category(r) == cat]
        return same[0] if same else CAT_TITLE.get(cat, cat)
    fam = listed_families()
    listed = sorted([r for r in roles if canon_category(r) in fam], key=lambda r: fam.index(canon_category(r)))
    return listed[0] if listed else (roles[0] if roles else "")


def listing_verdict(body, emails=(), blocked=None):
    """("", category) when the post should be listed; (reason, "") when it shouldn't be."""
    t = body or ""
    plain = re.sub(r"#\w+", " ", re.split(r"\[Text from the post's image or PDF\]", t)[0])
    if is_seeker_post(t):
        return "a job seeker's post, not a recruiter", ""
    if NOT_A_JOB_RE.search(t):
        return "says it isn't an official job post", ""
    if freshers_only(t[:400]):
        return "only for interns / freshers", ""
    if deal_note(t):
        return deal_note(t), ""
    sk = skip_company_note(company_in_post(t, list(emails)), t, list(emails))
    if sk:
        return sk, ""
    if re.search(r"freshers?\s*(&|and|\+|/)\s*experienced|looking for (your|an?) (next |exciting )?career opportunit", unicodedata.normalize("NFKC", t[:600]), re.I) \
            and emails and all(FREE_MAIL.search("@" + e.split("@")[-1]) for e in emails):
        return "a mass-hiring promo post with a personal email, not the company's", ""
    blocked = blocked if blocked is not None else learned_blocked()
    bad = lambda title: next((w for w in re.findall(r"[a-z][a-z0-9+#]{2,}", title.lower()) if w in blocked), "")
    blocks = post_blocks(t, list(emails))
    titles = [opening_of(b)[0] for b in blocks.values()] if blocks else roles_in_post(t)
    titles = [x for x in titles if x]
    head = " ".join([l for l in plain.splitlines() if l.strip()][:2])[:220]     # the post's title lines
    head = re.sub(r"sales\s+force", "salesforce", unicodedata.normalize("NFKC", head), flags=re.I)
    first = head.split("  ")[0] if "  " in head else ([l for l in plain.splitlines() if l.strip()] or [""])[0]
    if re.search(r"\b(trainer|faculty|instructor|tutor|teacher|mentor)\b", first, re.I) and not re.search(r"&|\band\b|/", first):
        return "a trainer / teaching role, not the job itself", ""
    if not titles:      # no clear title line: the post must name one of your roles in its opening, not only in hashtags or skills
        m = AP_TARGET.search(plain[:400]) or (re.search(r"\b\d+\+?\s*(open\s+)?(positions|openings|opportunities|roles|vacancies)\b", plain, re.I)
                                             and AP_TARGET.search(plain))
        if not m:
            return "couldn't tell which role it's for", ""
        titles = [m.group(0)]
    always = {w.lower() for w in (json.loads(LEARNED_FILE.read_text()).get("always_block") or [])} if LEARNED_FILE.exists() else set()
    tech = next((w for w in re.findall(r"[a-z][a-z0-9+#]{1,}", head.lower()) if w in always), "")
    if tech and not len(blocks) >= 2:   # the title lines name a technology you don't work with (Salesforce, SAP, ServiceNow...)
        return f"involves {tech}, which you've turned down before", ""
    hm = AP_TARGET.search(head)
    if hm and not ap_role_ok(titles[0]):   # "Manager – Business Analyst", "Associate Director – Product Owner": the title line names your role
        titles = [hm.group(0).title()] + titles
    good = [x for x in titles if ap_role_ok(x) and not bad(x)]
    many = len(titles) >= 3 or len(blocks) >= 2
    if not many and not (ap_role_ok(titles[0]) and not bad(titles[0])):
        why = f"{titles[0]} (involves {bad(titles[0])}, which you've turned down before)" if ap_role_ok(titles[0]) else titles[0]
        return f"not your role: {why}", ""         # "UiPath Developer" stays out even if "data analyst" appears further down
    if not good:
        return f"none of its openings are your roles ({', '.join(titles[:3])})", ""
    return "", canon_category(head, *good, t[:400]) or "Other"     # the title line first: "Senior Consultant – Business Analyst" is a BA role


def ap_priority(it):
    """Fresh posts get far more replies, so they go first; within the same freshness, posts for your target roles lead."""
    age = post_age_h(it)
    role_hit = bool(AP_TARGET.search(" ".join([str(it.get("role") or ""), str(it.get("headline") or ""), str(it.get("text") or "")[:300]])))
    return (0 if age <= 24 else 1 if age <= 48 else 2, 0 if role_hit else 1, age)


def ap_tidy_new():
    """Keeps the New list to posts auto-pilot can still act on: ones it skipped (not your role, intern/fresher, unclear)
    or gave up on (couldn't write an honest resume) move to Dismissed with the reason, so you can still pick them by hand."""
    with REC_LOCK, db() as c:
        rows = c.execute("select key, data from recruiters where status='new'").fetchall()
        last = {}
        for em, res, note in c.execute("select lower(email), result, note from autopilot_log order by at"):
            last[em] = (res, note or "")
        for key, d in rows:
            it = json.loads(d)
            if not it.get("ap_checked"):
                continue
            note = it.get("ap_note") or ""
            if not note:
                res, lnote = last.get(((it.get("emails") or [""])[0]).lower(), ("", ""))
                if res != "failed":
                    continue
                if lnote.startswith("Skipped:"):       # a deliberate skip, not a failure
                    it["status"] = "dismissed"; it["auto_note"] = lnote[len("Skipped:"):].strip()[:160]
                    _rec_put(c, it)
                    continue
                it["status"] = "failed"          # failed ones stay with your recruiter emails, under Failed
                it["fail_note"] = lnote[:160]
                _rec_put(c, it)
                continue
            it["status"] = "dismissed"
            it["auto_note"] = note
            _rec_put(c, it)
        # earlier failures that were moved to Dismissed: back to Failed
        for key, d in c.execute("select key, data from recruiters where status='dismissed'").fetchall():
            it = json.loads(d)
            n = it.get("auto_note") or ""
            if n.startswith("auto-pilot couldn't finish it: "):
                it["status"] = "failed"; it["fail_note"] = n[len("auto-pilot couldn't finish it: "):]; it.pop("auto_note", None)
                _rec_put(c, it)


def ap_tick():
    c = ap_cfg()
    if not c["enabled"] or AP["busy"]:
        return
    if ap_busy():
        AP["msg"] = ("Waiting for the recruiter-post search to finish" if STATE.get("posts_running") else
                     "Waiting for the Naukri batch to finish" if BATCH["running"] else "Waiting for the application in progress to finish")
        return
    off = not ap_in_hours()       # outside 9 AM–8 PM: keep preparing, hold the emails as drafts for 9 AM
    if off and ap_held_count() >= AP_HOLD_CAP:
        AP["msg"] = f"{ap_held_count()} emails are ready and go out from 9 AM; preparing more after that."
        return
    done = [x for x in ap_today() if x["result"] in ("sent", "applied")]
    if len(done) >= AP_DAILY_SAFETY_CAP:
        AP["msg"] = f"Safety stop: {len(done)} sent today."
        return
    AP["busy"] = True
    try:
        try:
            ap_tidy_new()
        except Exception as e:
            log("tidy new:", e)
        try:
            ap_check_scheduled()
        except Exception as e:
            log("scheduled check:", e)
        # the emails prepared overnight go out first, one at a time (only ones Gmail couldn't schedule)
        if not off and ap_send_held():
            return
        # 0) finish the job in hand first: if it stopped (AI limit, error), wait and retry the SAME job before starting another
        cur = AP.get("cur") or {}
        jid = str(cur.get("id") or "")
        if jid:
            p = PROGRESS.get(jid) or {}
            job = next((x for x in (jobs_cached().get("jobs") or []) if str(x.get("id")) == jid), {})
            lost = (not p or (p.get("state") == "running" and time.time() - float(((p.get("events") or [{}])[-1]).get("t") or 0) > 900)) \
                and time.time() - float(cur.get("t") or 0) > 900     # nothing heard for 15 min (restart, refused run)
            if (p.get("state") == "error" or lost) and job and job.get("status") != "Applied":
                tries = int(cur.get("tries") or 1)
                last = ((p.get("events") or [{}])[-1]).get("text", "")
                m = re.search(r"(\d{1,2}):(\d{2})(?::(\d{2}))?\s*IST", last)
                until = 0
                if m:
                    lt = time.localtime()
                    until = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), 0, 0, -1)) + 20
                    if until < time.time() - 6 * 3600:
                        until += 86400          # the reset time is tomorrow
                else:
                    until = float(cur.get("t") or 0) + 600   # no reset time given: give it 10 minutes before the next try
                if p.get("state") == "error" and not m:
                    # a real failure (safety checks, a bad post, a form error), not the AI limit: don't hold the queue for it.
                    # Move on now; the "second try after 40 minutes" step gives it one more go later without blocking anything.
                    ap_log("email" if "Email" in cur.get("label", "") else "naukri", {"id": jid, "role": job.get("role", ""), "company": job.get("company", "")},
                           job.get("email", ""), "failed", (last or "error")[:200])
                    log(f"auto-pilot: {jid} failed ({last[:80]}), moving on to the next one")
                    AP["cur"] = dict(cur, state="error", step=last, id="")
                    tries = 0
                elif tries >= 4:
                    ap_log("email" if "Email" in cur.get("label", "") else "naukri", {"id": jid, "role": job.get("role", ""), "company": job.get("company", "")},
                           job.get("email", ""), "failed", "gave up after 4 tries")
                    log(f"auto-pilot: gave up on {jid} after 4 tries, moving on")
                    AP["cur"] = None
                elif not tries:
                    pass
                elif time.time() < until:
                    AP["msg"] = f"Finishing {cur.get('label', 'this job')} first: the free AI resets at {time.strftime('%H:%M', time.localtime(until))}"
                    return
                else:
                    try:   # clear the old "Applying" mark, or the co-pilot refuses with "already being prepared"
                        post_n8n("hunt-set", {"id": jid, "status": "Sent"}, timeout=30)
                    except Exception:
                        pass
                    AP["send"].add(jid)
                    AP["cur"] = dict(cur, tries=tries + 1, t=time.time())
                    progress(jid, "read", f"Auto-pilot: finishing this one before moving on (try {tries + 1})")
                    apply_job(jid)
                    log(f"auto-pilot: retrying {jid} before starting anything new (try {tries + 1})")
                    return
        # 1) Naukri one-click jobs that clear the bar
        tried = ap_tried()
        nk = [j for j in naukri_batch_list() if int(j.get("score") or 0) >= c["min_score"] and j.get("id") not in tried] if c["do_naukri"] and not off else []
        if nk:
            AP["msg"] = f"Applying to {len(nk)} Naukri one-click job(s)"
            naukri_batch(nk[: AP_DAILY_SAFETY_CAP - len(done)], by_autopilot=True)
            return
        if not c["do_email"]:
            AP["msg"] = "Watching for Naukri one-click jobs (emails are off)."
            return
        if not off:
            sent_today = len([x for x in ap_today() if x["result"] == "sent" and x["kind"] == "email"])
            if sent_today >= AP_EMAIL_DAILY:
                AP["msg"] = f"{sent_today} emails sent today: stopping there so Gmail doesn't treat them as bulk mail. More tomorrow."
                return
            wait = ap_pace_wait()
            if wait > 0:
                AP["msg"] = "Spacing out emails so they don't look like bulk mail: next one around " + time.strftime("%H:%M", time.localtime(time.time() + wait))
                return
        # 2b) an email that started but never went out (AI limit, restart): try it once more after 40 minutes
        with REC_LOCK, db() as cx:
            cutoff = time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() - 2400))
            stale = cx.execute("select rowid, job_id, role, email from autopilot_log a where kind='email' and result in ('started','retried') and at <= ? and at >= ? "
                               "and job_id != '' and not exists (select 1 from autopilot_log b where b.job_id = a.job_id and (b.result in ('sent','retry2','scheduled') or (b.result = 'failed' and b.note like 'Skipped:%'))) order by at limit 1",
                               (cutoff, time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400)))).fetchone()
            if stale:
                cx.execute("update autopilot_log set result='retry2' where rowid=?", (stale[0],))
        if stale:
            jid, role, to = stale[1], stale[2], stale[3]
            job = next((x for x in (jobs_cached(True).get("jobs") or []) if x.get("id") == jid), {})
            if job and job.get("status") != "Applied" and ap_role_ok(role) and ap_role_ok(job.get("role", "")) and post_role_ok(rec_text_for(to), role) \
                    and not is_seeker_post(rec_text_for(to)) and not ap_already_sent(to, role):
                try:
                    post_n8n("hunt-set", {"id": jid, "status": "Sent"}, timeout=30)
                except Exception:
                    pass
                AP["send"].add(jid)
                progress(jid, "read", "Auto-pilot: trying this email again (the first try didn't finish)")
                apply_job(jid)
                AP["cur"] = {"id": jid, "label": f"Email (2nd try): {role} · {to}", "t": time.time()}
                log(f"auto-pilot: second try for {to} ({role})")
                return
        # 2a) posts skipped earlier for a low score: send them now that emails have no score bar
        if c["email_min_score"] <= 0:
            with REC_LOCK, db() as cx:
                row = cx.execute("select rowid, job_id, role, email from autopilot_log where kind='email' and result='skipped' and note like 'score %' order by at desc limit 1").fetchone()
                if row:
                    cx.execute("update autopilot_log set result='retried' where rowid=?", (row[0],))
            if row:
                jid, role, to = row[1], row[2], row[3]
                jrole = (next((x for x in (jobs_cached().get("jobs") or []) if x.get("id") == jid), {}) or {}).get("role", role)
                if not ap_role_ok(role) or not ap_role_ok(jrole) or not post_role_ok(rec_text_for(to), role) or is_seeker_post(rec_text_for(to)):
                    ap_log("email", {"id": jid, "role": role}, to, "skipped", "role outside your target roles" if ap_role_ok(role) is False else "the job has no clear role name")
                elif not ap_already_sent(to, role):
                    try:   # clear the old "Applying" mark, or the co-pilot refuses with "already being prepared"
                        post_n8n("hunt-set", {"id": jid, "status": "Sent"}, timeout=30)
                    except Exception:
                        pass
                    AP["send"].add(jid)
                    progress(jid, "read", "Auto-pilot: sending this one too (no score bar for emails)")
                    apply_job(jid)
                    log(f"auto-pilot: applying by email to {to} ({role}, earlier skipped for score)")
                    AP["cur"] = {"id": jid, "label": f"Email: {role} · {to}", "t": time.time()}
                    for it in rec_load(300):
                        if it.get("job_id") == jid or it.get("emails", [""])[0] == to:
                            rec_update({"key": it["key"]}, status="tailoring", job_id=jid, email_used=to)
                            break
                    return
        # 2) one recruiter post per tick (each needs a tailored resume): freshest posts first, target roles first among them
        for it in sorted(rec_load(300), key=ap_priority):
            if it.get("ap_checked") or not it.get("emails") or it.get("status") == "dismissed":
                continue
            lv, _ = listing_verdict(it.get("text"), it.get("emails") or [])
            if lv and it.get("category_user") and re.match(r"(not your role|none of its openings|couldn't tell)", lv):
                lv = ""      # you picked the role yourself in the dashboard: that decides, not the role reader
            if lv:
                rec_update({"key": it["key"]}, ap_checked=True, status="dismissed", auto_note=lv)
                continue
            sk = skip_company_note(company_in_post(it.get("text") or "", it.get("emails") or []), it.get("text"), it.get("emails"))
            if sk and not post_blocks(it.get("text"), it.get("emails")):
                rec_update({"key": it["key"]}, ap_checked=True, status="dismissed", auto_note=sk)
                continue
            if it.get("status") != "new" and not it.get("ap_done"):   # a many-openings post keeps going after its first email
                continue
            if post_age_h(it) > AP_MAX_POST_AGE_H:      # posts older than 15 days: the role is usually filled, so clear them out
                if it.get("status") == "new":
                    rec_update({"key": it["key"]}, status="dismissed", auto_note="older than 15 days")
                continue
            blocks = post_blocks(it.get("text"), it.get("emails"))
            if blocks:
                if ap_digest(it, blocks, c):
                    return   # one application per tick
                continue
            roles = roles_in_post(it.get("text") or "")
            # the role reader sometimes cuts a title at a dash ("Manager – Business Analyst" -> "Manager"): if the post's
            # headline names one of your target roles, use that instead of skipping the post
            head = (it.get("text") or "")[:300]
            hm = AP_TARGET.search(head)
            if hm and not any(AP_TARGET.search(r) for r in roles):
                roles = [hm.group(0).title()]
            if len(roles) >= 2 and not it.get("category_user"):
                roles = [r for r in roles if AP_TARGET.search(r)]
                if not roles:
                    rec_update({"key": it["key"]}, ap_checked=True, ap_note="no opening matching your target roles")
                    continue
            role = pick_role(it, roles) or re.sub(r"\bai\b", "AI", (it.get("role") or "").title())   # never leave it blank ("Role" in the PDF name)
            to = it["emails"][0]
            if deal_note(it.get("text")):
                rec_update({"key": it["key"]}, ap_checked=True, status="dismissed", auto_note=deal_note(it.get("text")))
                continue
            if not roles and not post_role_ok(it.get("text"), role):
                rec_update({"key": it["key"]}, ap_checked=True, ap_note="couldn't tell which role the post is for")
                ap_log("email", {"id": "", "role": role, "company": ""}, to, "skipped", "couldn't tell which role the post is for")
                continue
            if NOT_A_JOB_RE.search(it.get("text") or ""):
                rec_update({"key": it["key"]}, ap_checked=True, status="dismissed", auto_note="says it isn't an official job post (career-information / aggregator)")
                continue
            why = "only for interns / freshers" if freshers_only((it.get("text") or "")[:400]) else \
                  "" if ap_role_ok(role or it.get("role", "")) else "role outside your target roles"
            if why:
                rec_update({"key": it["key"]}, ap_checked=True, ap_note=why)
                ap_log("email", {"id": "", "role": role or it.get("role", ""), "company": ""}, to, "skipped", why)
                continue
            if ap_already_sent(to, role or it.get("role", "")):
                rec_update({"key": it["key"]}, ap_checked=True, ap_note="already emailed this recruiter for this role")
                continue
            company = company_in_post(it.get("text") or "", it.get("emails") or [])
            AP["msg"] = f"Scoring a post from {it.get('name') or to}"
            AP["cur"] = {"id": "", "label": f"Email: {role or it.get('role', '').title()} · {it.get('name') or to}", "t": time.time(),
                         "step": "Reading the post and scoring your fit"}
            r = start_post_application(it, {"email": to, "role": role, "company": company, "single": len(roles) < 2},
                                       min_score=c["email_min_score"] if c["email_min_score"] > 0 else None, auto_send=True)
            rec_update({"key": it["key"]}, ap_checked=True, ap_score=r.get("score"))
            if r.get("skipped"):
                ap_log("email", {"id": r.get("id"), "role": role or it.get("role", ""), "company": company}, to, "skipped",
                       f"score {r.get('score')} under {c['min_score']}")
                log(f"auto-pilot: skipped post from {to} (score {r.get('score')})")
                continue
            if r.get("ok"):
                ap_log("email", {"id": r.get("id"), "role": role or it.get("role", ""), "company": company}, to, "started")
                AP["cur"] = dict(AP["cur"] or {}, id=r.get("id"), step="")
                log(f"auto-pilot: applying by email to {to} ({role or it.get('role', '')}, score {r.get('score')})")
                AP["last"] = f"{role or it.get('role', '')} · {to}"
            return   # one application per tick
        pc = auto_cfg()
        AP["cur"] = None      # nothing in hand: the dashboard shows "Waiting" instead of the last (finished) job
        AP["msg"] = ("All current recruiter posts are done; next post search around " + time.strftime("%H:%M", time.localtime(max(time.time(), float(pc.get("last_run") or time.time()) + 600)))
                     if pc.get("enabled") and not pc.get("paused") else "All current recruiter posts are done. Searching is paused, so press Resume searching or Search posts for more.")
    except Exception as e:
        log("auto-pilot:", e)
    finally:
        AP["busy"] = False


def ap_summary():
    c = ap_cfg()
    today = time.strftime("%Y-%m-%d")
    if not c["summary"] or c.get("summary_sent") == today or time.localtime().tm_hour < 20:
        return
    rows = ap_summary_rows(today)
    if not rows:
        return
    esc = lambda x: str(x or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    sent = [r for r in rows if r["result"] == "sent"]
    skipped = [r for r in rows if r["result"] == "skipped"]
    failed = [r for r in rows if r["result"] == "failed"]
    pending = [r for r in rows if r["result"] == "in progress"]
    held = [r for r in rows if r["result"] == "scheduled for 9 AM"]
    lines = "".join(f"<tr><td style='padding:4px 10px 4px 0'>{esc(r['at'][-5:])}</td><td style='padding:4px 10px 4px 0'>{'Email' if r['kind'] == 'email' else 'Naukri'}</td>"
                    f"<td style='padding:4px 10px 4px 0'><b>{esc(r['role'])}</b>{' · ' + esc(r['company']) if r['company'] and r['company'] != 'Unknown' else ''}</td><td style='padding:4px 10px 4px 0'>{esc(r['email'])}</td>"
                    f"<td style='padding:4px 0'>{esc(r['result'])}{' (' + esc(r['note']) + ')' if r['note'] else ''}</td></tr>" for r in rows)
    parts = [f"<b>{len(sent)}</b> sent"] + [f"{len(x)} {t}" for x, t in ((held, "scheduled for 9 AM"), (skipped, "skipped"), (failed, "failed"), (pending, "still in progress")) if x]
    html = (f"<div style='font-family:Arial,sans-serif;font-size:14px'><div>Auto-pilot today: {', '.join(parts)}.</div><div><br></div><table style='font-size:13px;border-collapse:collapse'>{lines}</table>"
            "<div><br></div><div style='color:#666'>Open the Job Agent dashboard to see details or turn auto-pilot off.</div></div>")
    try:
        if not PROFILE.get("email"):
            return
        r = post_n8n("hunt-mail", {"to": PROFILE["email"],
                                    "subject": f"Job Agent auto-pilot: {len(sent)} sent today ({time.strftime('%d %b')})", "html": html}, timeout=60)
        if r.get("ok"):
            ap_save(summary_sent=today)
            log("auto-pilot daily summary emailed")
    except Exception as e:
        log("auto-pilot summary:", e)


def ap_sent_ids():
    with REC_LOCK, db() as c:
        c.execute("create table if not exists autopilot_log (at text, kind text, job_id text, role text, company text, email text, result text, note text)")
        return {str(x[0]) for x in c.execute("select job_id from autopilot_log where result in ('sent','applied') and job_id != ''")}


def unstick_jobs():
    """Jobs left in 'Applying' for over 30 minutes with no live activity (a restart or an AI timeout) go back to your list to retry."""
    now = time.time()
    allj = jobs_cached(True).get("jobs") or []
    try:   # anything the auto-pilot sent but the tracker missed (n8n restarted mid-update) is marked Applied
        done = ap_sent_ids()
        for j in allj:
            if str(j.get("id")) in done and j.get("status") not in ("Applied", "Applying", "Filling form"):
                post_n8n("hunt-set", {"id": j["id"], "status": "Applied"}, timeout=30)
                log(f"repaired job {j['id']} ({j.get('role')}): it was sent, marked Applied")
    except Exception as e:
        log("repair:", e)
    for j in allj:
        if j.get("status") not in ("Applying", "Filling form"):
            continue
        try:
            age = (now - time.mktime(time.strptime(j.get("updated", ""), "%Y-%m-%d %H:%M"))) / 60
        except Exception:
            continue
        p = PROGRESS.get(str(j.get("id"))) or {}
        last = float(((p.get("events") or [{}])[-1]).get("t") or 0)
        m_ = meta_all().get(str(j.get("id"))) or {}
        sent_ = m_.get("last") == "applied" or (j.get("source") == "Recruiter post" and ap_already_sent(j.get("email") or "", j.get("role") or ""))
        if sent_:   # it went through, only the tracker missed it (e.g. n8n restarted mid-update): repair, don't reset
            try:
                post_n8n("hunt-set", {"id": j["id"], "status": "Applied"}, timeout=30)
                log(f"repaired job {j['id']} ({j.get('role')}): it was sent, marked Applied")
            except Exception as e:
                log("repair:", e)
            continue
        if str(j.get("id")) == str((AP.get("cur") or {}).get("id")) and ap_cfg().get("enabled"):
            continue   # auto-pilot is finishing this one itself
        gave_up = p.get("state") == "error" and now - last > 120     # the AI gave up (e.g. daily limit): don't wait 30 min
        if not gave_up and (age < 30 or (p.get("state") == "running" and now - last < 600)):
            continue
        note = "Didn't finish earlier (the helper restarted or the AI timed out). Click Apply to try again."
        try:
            post_n8n("hunt-set", {"id": j["id"], "status": "Sent"}, timeout=30)
            meta_set(j["id"], last="stale", note=note)
            if j.get("source") == "Recruiter post":
                rec_update({"job_id": j["id"]}, status="failed")
            log(f"unstuck job {j['id']} ({j.get('role')}): back in To decide")
            if str(j.get("id")) == str((AP.get("cur") or {}).get("id")):
                AP["cur"] = dict(AP["cur"], state="error", step="Didn't finish (stalled), moved back to your list")
        except Exception as e:
            log("unstick:", e)
    JOBS["t"] = 0


HUNT_LAST = LOGS / "hunt_last.json" if "LOGS" in globals() else Path.home() / "job-hunter" / "logs" / "hunt_last.json"


def hunt_mark():
    try:
        HUNT_LAST.write_text(json.dumps({"t": time.time()}))
    except Exception:
        pass


def hunt_catchup():
    """n8n's own search runs at 9 AM and 6 PM, but only if the Job Agent is running then. Since it's started by hand,
    those runs are easily missed: if no new job has come in for 12 hours, run the search now (at most every 3 hours)."""
    hr = time.localtime().tm_hour
    if not (8 <= hr < 23) or not n8n_up():
        return
    if auto_cfg().get("paused"):      # you paused searching: no automatic searches of any kind until you resume
        return
    try:
        last = float(json.loads(HUNT_LAST.read_text()).get("t") or 0)
    except Exception:
        last = 0
    if time.time() - last < 3 * 3600:
        return
    jobs = [j for j in (jobs_cached().get("jobs") or []) if j.get("source") != "Recruiter post"]
    newest = max((str(j.get("found") or "")[:16] for j in jobs), default="")
    try:
        age = (time.time() - time.mktime(time.strptime(newest, "%Y-%m-%d %H:%M"))) / 3600 if newest else 99
    except Exception:
        age = 99
    if age < 12:
        return
    hunt_mark()
    log(f"job search: the newest job is {age:.0f} h old (missed scheduled runs), searching now")
    progress("hunt", "settings", "Catching up: no new jobs for a while, searching now")
    threading.Thread(target=lambda: post_n8n("hunt-run", {}, timeout=30), daemon=True).start()


def autopilot_loop():
    n = 0
    while True:
        AP["next"] = time.time() + 30
        AP["wake"].wait(30)          # every 30s, or right away when you turn auto-pilot on
        AP["wake"].clear()
        try:
            n += 1
            if n % 10 == 1:
                unstick_jobs()
            if n % 10 == 3:
                hunt_catchup()
            ap_tick()
            if AP.get("cur") != ap_cfg().get("cur"):
                ap_save(cur=AP.get("cur"))
            ap_summary()
        except Exception as e:
            log("auto-pilot loop:", e)


JOBS = {"t": 0, "data": {"ok": False, "jobs": []}}
JOBS_SAVED = HOME / "logs" / "jobs_last.json"
try:    # the last good job list, so a restart or a busy moment never shows an empty list
    _d = json.loads(JOBS_SAVED.read_text())
    if _d.get("ok") and _d.get("jobs"):
        JOBS["data"] = _d
except Exception:
    pass
JOBS_LOCK = threading.Lock()


def jobs_cached(force=False):
    """Job Hunt rows via n8n, cached for 30s so the dashboard stays instant."""
    with JOBS_LOCK:
        age = time.time() - JOBS["t"]
        # each read pulls the whole tracker through n8n (and n8n keeps a copy of every run), so even "fresh" reads reuse one under 15 s old
        if (force and age > 15) or age > 60 or not JOBS["t"]:
            try:
                d = {}
                for attempt in range(3):     # while a search is writing to the sheet, Google sometimes refuses a read for a moment
                    try:
                        d = post_n8n("hunt-list", {}, timeout=40)
                        if d.get("ok"):
                            break
                    except Exception as e:
                        if attempt == 2 or "timed out" in str(e).lower():
                            raise
                    time.sleep(3)
                if d.get("ok"):
                    # a read taken mid-search can come back short: jobs are never deleted, so keep any the old list had
                    old = {j.get("id"): j for j in (JOBS["data"].get("jobs") or []) if j.get("id")}
                    got = {j.get("id") for j in (d.get("jobs") or [])}
                    miss = JOBS.setdefault("miss", {})
                    for i in list(miss):
                        if i in got:
                            miss.pop(i)
                    missing = []
                    for i, j in old.items():
                        if i not in got:
                            miss[i] = miss.get(i, 0) + 1
                            if miss[i] < 3:
                                missing.append(j)
                    if missing:
                        d["jobs"] = (d.get("jobs") or []) + missing
                        log(f"job list: the read came back without {len(missing)} job(s); kept them from the last list")
                    meta = meta_all()
                    for j in d.get("jobs") or []:
                        if j.get("deal") and j.get("status") in ("Sent", "Match", "Unscored", "Below bar", "Saved for later"):
                            j["status"] = "Skipped"
                            threading.Thread(target=lambda jid=j["id"], dn=j["deal"]: (post_n8n("hunt-set", {"id": jid, "status": "Skipped"}, timeout=30),
                                             meta_set(jid, note="Skipped automatically: " + dn)), daemon=True).start()   # Naukri jobs found to apply on the company's site are not one-click
                        sk = skip_company_note(j.get("company"), "", ()) if j.get("status") in ("Sent", "Match", "Unscored", "Below bar", "Saved for later", "Ready for review", "Needs you") else ""
                        if sk:
                            j["status"] = "Skipped"
                            threading.Thread(target=lambda jid=j["id"], note=sk: (post_n8n("hunt-set", {"id": jid, "status": "Skipped"}, timeout=30),
                                             meta_set(jid, note="Skipped automatically: " + note)), daemon=True).start()
                        if j.get("applyType") == "naukri" and (meta.get(str(j.get("id"))) or {}).get("external"):
                            j["applyType"] = "naukri-external"
                    JOBS.update(t=time.time(), data=d, err=0)
                    GOOGLE_CREDS.update(names=[], t=time.time())
                    try:
                        JOBS_SAVED.write_text(json.dumps(d, ensure_ascii=False))
                    except Exception:
                        pass
            except Exception as e:
                JOBS["t"] = time.time() - 45      # try again in ~15 s, keep showing the last good list meanwhile
                JOBS["err"] = time.time()
                log("job list failed (showing the last good list):", e)
        out = JOBS["data"]
        if JOBS.get("err"):
            gx = google_expired()
            out = dict(out, ok=bool(out.get("jobs")), stale=True, google_expired=gx,
                       err=(f"Your Google login in n8n has expired ({', '.join(gx)}). Click “🔑 Reconnect Google” and sign in again in the tabs that open. Showing the last list." if gx else
                            "Couldn't read your job list from Google Sheets just now (the Google connection in n8n may need reconnecting). Showing the last list."))
        return out


# ---------------- AI usage: tokens used per model in the last 24 h vs the free daily limit ----------------
AI_MODELS = {   # the text models this Groq account can use, and what the agent uses each one for
    "openai/gpt-oss-120b": "Writes your resumes (main)",
    "qwen/qwen3.8-27b": "Reviews resumes · backup resume writer · backup email writer",
    "openai/gpt-oss-20b": "Finds ATS keywords · scores jobs · writes emails · last-resort resume writer",
}
AIU = {"t": 0, "data": None, "busy": False}


def ai_usage(force=False):
    if AIU["busy"] or (not force and AIU["data"] and time.time() - AIU["t"] < 180):
        return AIU["data"]
    def run():
        AIU["busy"] = True
        try:
            env = dict(os.environ, PATH=PATHS)
            subprocess.run(["docker", "cp", str(Path(__file__).with_name("aiusage.js")), "n8n:/tmp/aiusage.js"], env=env, capture_output=True, timeout=30)
            subprocess.run(["docker", "exec", "-u", "root", "n8n", "chmod", "644", "/tmp/aiusage.js"], env=env, capture_output=True, timeout=30)
            r = subprocess.run(["docker", "exec", "n8n", "node", "--max-old-space-size=1024", "/tmp/aiusage.js"], env=env, capture_output=True, text=True, timeout=120)
            out = r.stdout.strip().splitlines()
            if not out:     # n8n still starting (or stopped): say so instead of "list index out of range"
                log("AI usage: n8n not ready yet, will try again shortly")
                return
            d = json.loads(out[-1])
            d["roles"] = AI_MODELS
            d["daily_limit"] = 200000
            d["checked"] = time.time()
            AIU.update(data=d, t=time.time())
        except Exception as e:
            log("AI usage:", str(e)[:160])
        finally:
            AIU["busy"] = False
    threading.Thread(target=run, daemon=True).start()
    return AIU["data"]


def n8n_up():
    try:
        with urllib.request.urlopen(f"{N8N}/healthz", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


GOOGLE_CREDS = {"t": 0, "names": []}   # n8n Google logins seen as expired in n8n's recent log
N8N_CRED_JS = ("const s=require('/usr/local/lib/node_modules/n8n/node_modules/sqlite3');"
               "new s.Database('/home/node/.n8n/database.sqlite',s.OPEN_READONLY).all("
               "\"select id,name from credentials_entity where type like 'google%OAuth2Api' or type='gmailOAuth2' order by name\","
               "(e,r)=>console.log(JSON.stringify(r||[])))")


def google_expired(force=False):
    """Names of n8n credentials whose Google login has expired (from n8n's last 5 min of log; checked at most every 2 min)."""
    if not force and time.time() - GOOGLE_CREDS["t"] < 120:
        return GOOGLE_CREDS["names"]
    GOOGLE_CREDS["t"] = time.time()
    try:
        r = subprocess.run([DOCKER, "logs", "--since", "5m", "n8n"], capture_output=True, text=True, timeout=10,
                           env=dict(os.environ, PATH=PATHS))
        GOOGLE_CREDS["names"] = sorted(set(re.findall(r'The credential "([^"]+)" needs to be reconnected', (r.stdout or "") + (r.stderr or ""))))
    except Exception:
        pass
    return GOOGLE_CREDS["names"]


def reconnect_google():
    """Open n8n's page for every Google login (expired ones first) in the default browser, so all can be signed in again in one go."""
    rows = []
    try:
        r = subprocess.run([DOCKER, "exec", "n8n", "node", "-e", N8N_CRED_JS], capture_output=True, text=True, timeout=20,
                           env=dict(os.environ, PATH=PATHS))
        rows = json.loads((r.stdout or "[]").strip().splitlines()[-1])
    except Exception as e:
        log("reconnect google: couldn't list n8n's Google logins:", str(e)[:120])
    bad = set(google_expired(force=True))
    rows.sort(key=lambda x: x.get("name") not in bad)
    urls = [f"http://localhost:5678/home/credentials/{x['id']}" for x in rows if x.get("id")] or ["http://localhost:5678/home/credentials"]
    for u in urls:
        try:
            subprocess.run(["/usr/bin/open", u], timeout=10)
        except Exception:
            pass
        time.sleep(0.8)
    log(f"reconnect google: opened {len(urls)} login page(s): " + ", ".join(x.get("name", "") for x in rows))
    return [x.get("name", "") for x in rows]


def dashboard_action(a):
    act = a.get("action")
    jid = str(a.get("id") or "")
    if act == "reconnect_google":
        names = reconnect_google()
        return {"ok": True, "msg": (f"Opened {len(names)} Google login pages in your browser. In each: Switch account (or Reconnect) and sign in."
                                    if names else "Opened n8n's Credentials page in your browser. Open each Google login and reconnect it.")}
    if act == "hunt":
        progress("hunt", "settings", "Starting the job search")
        hunt_mark()
        threading.Thread(target=lambda: post_n8n("hunt-run", {}, timeout=30), daemon=True).start()
        return {"ok": True, "msg": "Hunt started: new cards arrive in Telegram and here in a few minutes."}
    if act == "apply":
        cur = next((j for j in (JOBS["data"].get("jobs") or []) if j.get("id") == jid), {})
        if cur.get("status") in ("Applying", "Filling form"):
            try:
                age = (time.time() - time.mktime(time.strptime(cur.get("updated", ""), "%Y-%m-%d %H:%M"))) / 60
            except Exception:
                age = 99
            if age < 15:
                return {"ok": False, "error": f"Already in progress (started {cur.get('updated', '')[-5:]}). If it seems stuck, Retry appears after 15 minutes."}
        if cur.get("status") == "Applied":
            return {"ok": False, "error": "Already applied."}
        sk = skip_company_note(cur.get("company"), "", ())
        if sk:
            return {"ok": False, "error": "Skipped: " + sk}
        with PROG_LOCK:
            PROGRESS.pop(jid, None)
        progress(jid, "read", "Checking the job and your fit")
        apply_job(jid)
        return {"ok": True, "msg": "Started."}
    if act == "apply_all_naukri":
        if BATCH["running"]:
            return {"ok": False, "error": "Already applying to Naukri jobs."}
        n = len(naukri_batch_list())
        if not n:
            return {"ok": False, "error": "No Naukri one-click jobs waiting in your list."}
        threading.Thread(target=naukri_batch, daemon=True).start()
        return {"ok": True, "msg": f"Applying to {n} Naukri one-click job{'s' if n != 1 else ''}, one at a time."}
    if act == "stop_batch":
        BATCH["stop"] = True
        return {"ok": True, "msg": "Stopping after the current job."}
    if act in ("skip", "later", "undo"):
        st = {"skip": "Skipped", "later": "Saved for later", "undo": "Sent"}[act]
        post_n8n("hunt-set", {"id": jid, "status": st}, timeout=30)
        JOBS["t"] = 0
        return {"ok": True, "msg": {"skip": "Skipped.", "later": "Kept for later.", "undo": "Back in your list."}[act]}
    if act == "start":
        threading.Thread(target=start_all, daemon=True).start()
        return {"ok": True, "msg": "Starting everything…"}
    if act == "link":
        url = (a.get("url") or "").strip()
        if not re.match(r"https?://", url):
            return {"ok": False, "error": "That doesn't look like a link."}
        with PROG_LOCK:
            PROGRESS.pop("pending", None)
        progress("pending", "read", "Reading the job post from your link")
        send_to_bot(url)
        return {"ok": True, "msg": "Started.", "id": "pending"}
    if act == "applied":
        report({"id": jid, "company": a.get("company"), "role": a.get("role"), "url": a.get("link"), "applyType": a.get("applyType")},
               "applied", "Marked applied from the dashboard.")
        return {"ok": True, "msg": "Logged as applied in your tracker."}
    if act == "open":
        TASKS.put(("open", {"url": a.get("url")}, None))
        return {"ok": True, "msg": "Opened in the Job Agent window."}
    if act == "posts":
        if STATE.get("posts_running"):
            return {"ok": False, "error": "A search is already running."}
        STATE.update(posts_running=True, posts_stop=False, posts_msg="Queued…")
        auto_save(queries=[q for q in (a.get("queries") or []) if q.strip()] or DEFAULT_POST_QUERIES,   # a one-off search: keeps "paused" as it was
                  india_only=a.get("india_only", True), reloc=a.get("reloc", True), gulf=a.get("gulf", True), region=a.get("region", ""), last_run=time.time())
        progress("posts", "search", "Searching fresh LinkedIn posts")
        TASKS.put(("posts", {"queries": a.get("queries") or [], "limit": a.get("limit") or 50, "india_only": a.get("india_only", True),
                             "reloc": a.get("reloc", True), "gulf": a.get("gulf", True)}, None))
        return {"ok": True, "msg": "Searching fresh LinkedIn posts in the Job Agent window."}
    if act == "posts_pause":
        auto_save(enabled=False, paused=True)
        if STATE.get("posts_running"):
            STATE.update(posts_stop=True, posts_msg="Pausing after the current search line…")
        else:
            STATE["posts_msg"] = "Searching is paused."
        return {"ok": True, "msg": "Searching paused. Hourly search is off until you resume."}
    if act == "posts_resume":
        auto_save(enabled=True, paused=False)
        if not STATE.get("posts_running"):
            c = auto_cfg()
            STATE.update(posts_running=True, posts_stop=False, posts_msg="Queued…")
            auto_save(last_run=time.time())
            progress("posts", "search", "Searching fresh LinkedIn posts")
            TASKS.put(("posts", {"queries": c["queries"], "limit": 50, "india_only": c["india_only"], "reloc": c.get("reloc", True), "gulf": c.get("gulf", True)}, None))
        return {"ok": True, "msg": "Searching resumed: running now, then every hour."}
    if act == "posts_region":   # "Which roles to keep": saved at once, used by the hourly post search AND the job search
        rg = str(a.get("region") or "all")
        c = auto_save(region=rg, india_only=rg != "any", reloc=rg in ("all", "reloc", "any"), gulf=rg in ("all", "india_gulf", "any"))
        return {"ok": True, "msg": {"india": "India only: post and job searches skip roles abroad.", "india_gulf": "India + Gulf.",
                                    "reloc": "India + abroad with relocation.", "all": "India + Gulf + abroad with relocation.",
                                    "any": "Anywhere."}.get(rg, "Saved.")}
    if act == "posts_remote":
        c = auto_save(remote=bool(a.get("remote")))
        return {"ok": True, "msg": "Remote jobs are kept too: remote in India, and remote worldwide when it's open to India." if c["remote"]
                else "Remote jobs outside your chosen locations are skipped."}
    if act == "posts_auto":
        c = auto_save(enabled=bool(a.get("enabled")))
        return {"ok": True, "msg": "Hourly search is on." if c["enabled"] else "Hourly search is off."}
    if act == "dismiss_post":
        it = next((r for r in rec_load() if r.get("key") == a.get("key")), None)
        rec_update({"key": a.get("key")}, status="dismissed", prev_status=(it or {}).get("status", "new"))
        return {"ok": True}
    if act == "restore_post":
        it = next((r for r in rec_load() if r.get("key") == a.get("key")), None)
        rec_update({"key": a.get("key")}, status=(it or {}).get("prev_status") or "new")
        return {"ok": True}
    if act == "star_post":
        rec_update({"key": a.get("key")}, starred=bool(a.get("starred")))
        return {"ok": True}
    if act == "category_post":
        it = next((r for r in rec_load() if r.get("key") == a.get("key")), {})
        rec_update({"key": a.get("key")}, category=str(a.get("category") or "").strip()[:40], category_user=True,
                   **({"ap_checked": False, "ap_note": "", "ap_done": []} if it.get("status") in ("new", "failed") else {}))
        return {"ok": True}
    if act == "post_roles":
        it = next((r for r in rec_load() if r.get("key") == a.get("key")), None)
        if not it:
            return {"ok": False, "error": "Post not found."}
        rs = roles_in_post(it.get("text") or "")
        if it.get("category_user") and it.get("category") not in ("", "Other", None):
            rs = [pick_role(it, rs)]
        else:
            p1 = pick_role(it, rs)
            rs = ([p1] if p1 else []) + [r for r in rs if r != p1]
        return {"ok": True, "roles": rs, "apps": it.get("apps") or {},
                "company": it.get("company_ok") if "company_ok" in it else company_in_post(it.get("text") or "", it.get("emails") or [])}
    if act == "draft_post":
        it = next((r for r in rec_load() if r.get("key") == a.get("key")), None)
        if not it:
            return {"ok": False, "error": "Post not found."}
        return start_post_application(it, a)
    if act == "resume":
        jid = str(a.get("id") or "")
        if not jid:
            return {"ok": False, "error": "No job."}
        RESUME.setdefault(jid, {"tries": 0, "at": 0, "for": 0})["tries"] = 0
        threading.Thread(target=resume_job, args=(jid,), daemon=True).start()
        return {"ok": True, "msg": "Resuming."}
    if act == "autopilot":
        kw = {k: bool(a[k]) for k in ("do_email", "do_naukri") if k in a}
        if a.get("enabled") and kw and not any(kw.values()):
            return {"ok": False, "error": "Pick at least one: recruiter emails or Naukri one-click."}
        c = ap_save(enabled=bool(a.get("enabled")), **kw, **({"min_score": int(a["min_score"])} if a.get("min_score") else {}))
        log("auto-pilot", "ON" if c["enabled"] else "OFF")
        if c["enabled"]:
            AP["msg"] = "Starting…"
            AP["wake"].set()
        return {"ok": True, "msg": "Auto-pilot is on: it will apply and send by itself." if c["enabled"] else "Auto-pilot is off."}
    return {"ok": False, "error": "unknown action"}


def start_post_application(it, a, min_score=None, auto_send=False):
    """Recruiter post -> scored job row -> tailored resume -> Gmail draft (or, on auto-pilot, a sent email)."""
    if True:
        to = a.get("email") or (it.get("emails") or [""])[0]
        sk = skip_company_note(a.get("company") or "", it.get("text") if not post_blocks(it.get("text"), it.get("emails")) else "", [to])
        if sk:
            return {"ok": False, "error": "Skipped: " + sk}
        role = tidy_role(a.get("role")) or (a.get("role") or "").strip()
        nm = re.sub(r"[^a-z ]", "", (it.get("name") or "").lower()).strip()
        if nm and len(nm) > 3 and role.lower().startswith(nm):      # "Debaprasad Haldar Business Analyst": the poster's name isn't the role
            role = tidy_role(role[len(nm):]) or role
        company = re.sub(r"[\\/:*?\"<>|]+", " ", str(a.get("company") or "")).strip()[:40]
        link, text = it.get("link") or "", it.get("text") or ""
        # posts found without their own permalink share the search page / the poster's activity page as "link": tag each post
        # with its key so two different posts never land on (and overwrite) the same job row
        if not re.search(r"/(feed/update|posts)/|urn:li:(activity|share|ugcPost)", link):
            link = link.split("#")[0] + "#post-" + str(it.get("key") or "")[:16]
        if role and not a.get("single"):   # one opening out of several: its own job row and a resume tailored to just this role
            link = link + ("&" if "#" in link else "#") + "role-" + re.sub(r"[^a-z0-9]+", "-", role.lower()).strip("-")
            text = f"APPLYING FOR THIS ROLE ONLY: {role}\n(This post lists several openings; tailor the resume and email to {role} only.)\n\n" + text
        r = post_n8n("hunt-link", {"url": link, "text": text, "email": to, "recruiter": it.get("name") or "",
                                   "company": company, "company_locked": True, **({"role": role} if role else {})}, timeout=120)
        if not r.get("ok") or not r.get("id"):
            return {"ok": False, "error": "Couldn't read that post as a job."}
        if min_score is not None and (r.get("score") is None or int(r.get("score") or 0) < min_score):
            return {"ok": True, "skipped": True, "id": r["id"], "score": r.get("score")}
        if auto_send:
            AP["send"].add(r["id"])
        apps = dict(it.get("apps") or {})
        rec_update({"key": it["key"]}, company_ok=company)
        if role and not a.get("single"):
            apps[role] = {"job_id": r["id"], "email": to, "state": "tailoring", "at": time.strftime("%Y-%m-%d %H:%M")}
        rec_update({"key": it["key"]}, status="tailoring", job_id=r["id"], email_used=to, **({"apps": apps} if role and not a.get("single") else {}))
        progress(r["id"], "read", "Read the recruiter's post and scored your fit")
        apply_job(r["id"], text, {"email": to, "recruiter": it.get("name") or "", "url": link, **({"company": company} if company else {})})
        JOBS["t"] = 0
        return {"ok": True, "msg": "Started.", "id": r["id"], "score": r.get("score")}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/health"):
            return self._send(200, {"ok": True, "queue": TASKS.qsize()})
        if self.path in ("/", "/index.html") or self.path.startswith("/?"):
            html = (HERE / "dashboard.html").read_text().replace("__HUNT_KEY__", KEY).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return
        if self.path.startswith("/api/region"):   # read by n8n's job search, so it follows the same choice
            c = auto_cfg()
            return self._send(200, {"ok": True, "india_only": c["india_only"], "reloc": c["reloc"], "gulf": c["gulf"], "region": c.get("region", ""),
                                    "remote": c.get("remote", True)})
        if self.path.startswith("/api/ai"):
            d = ai_usage(force="refresh" in self.path)
            try:
                rt = ai_router.summary()
            except Exception:
                rt = {}
            return self._send(200, {"ok": bool(d), "data": d, "busy": AIU["busy"], "router": rt})
        if self.path.startswith("/api/jobs"):
            return self._send(200, jobs_cached(force="fresh=1" in self.path))
        if self.path.startswith("/files/"):
            from urllib.parse import unquote
            name = Path(unquote(self.path[len("/files/"):].split("?")[0])).name
            fp = RESUMES / name
            if not fp.is_file():
                return self._send(404, {"ok": False})
            data = fp.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path.startswith("/api/state"):
            try:
                tail = LOG.read_text().splitlines()[-60:]
            except Exception:
                tail = []
            recs = rec_sync(rec_load(800))
            return self._send(200, {"ok": True, "queue": TASKS.qsize(), "n8n": n8n_up(), "posts": STATE, "log": tail, "recruiters": recs,
                                    "system": system_status(), "meta": meta_all(), "progress": PROGRESS,
                                    "posts_auto": auto_cfg(),
                                    "batch": {k: v for k, v in BATCH.items() if k != "auto"},
                                    "autopilot": dict(ap_cfg(), today=ap_today()[-30:], msg=AP["msg"], last=AP["last"], busy=AP["busy"],
                                                      current=ap_current(), next=AP["next"])})
        self._send(404, {"ok": False})

    def do_POST(self):
        if self.path.startswith("/v1/chat/completions"):   # n8n's AI calls: spread across Groq, Gemini, Mistral and NVIDIA
            ip = self.client_address[0]
            if not (ip.startswith("127.") or ip == "::1" or ip.startswith("192.168.65.") or re.match(r"172\.(1[6-9]|2\d|3[01])\.", ip)):
                return self._send(403, {"error": {"message": "forbidden"}})
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            auth = self.headers.get("Authorization") or ""
            try:
                code, out = ai_router.complete(json.loads(raw or b"{}"), auth[7:].strip() if auth.lower().startswith("bearer ") else "", log=log)
            except Exception as e:
                log("ai router failed:", traceback.format_exc()[-400:])
                code, out = 502, json.dumps({"error": {"message": f"router: {e}"}}).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return
        if self.headers.get("x-hunt-key") != KEY:
            return self._send(403, {"ok": False, "error": "forbidden"})
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.startswith("/api/progress"):
            try:
                b = json.loads(raw or b"{}")
                progress(b.get("id"), b.get("key") or "step", str(b.get("text") or "")[:300], b.get("state") or "running")
            except Exception:
                pass
            return self._send(200, {"ok": True})
        if self.path.startswith("/api/action"):
            try:
                return self._send(200, dashboard_action(json.loads(raw or b"{}")))
            except Exception as e:
                log("dashboard action failed:", traceback.format_exc()[-400:])
                return self._send(500, {"ok": False, "error": str(e)[:200]})
        if self.path.startswith("/gsched"):
            data = json.loads(raw or b"{}")
            reply = queue.Queue()
            TASKS.put(("gmail_schedule", data, reply))
            try:
                return self._send(200, reply.get(timeout=180))
            except queue.Empty:
                return self._send(504, {"ok": False, "error": "timed out"})
        if self.path.startswith("/jd") or self.path.startswith("/search") or self.path.startswith("/debug"):
            data = json.loads(raw or b"{}")
            reply = queue.Queue()
            TASKS.put(("search" if self.path.startswith("/search") else "debug" if self.path.startswith("/debug") else "jd", data, reply))
            try:
                return self._send(200, reply.get(timeout=55))
            except queue.Empty:
                return self._send(504, {"ok": False, "error": "timeout"})
        if self.path.startswith("/open"):
            TASKS.put(("open", json.loads(raw or b"{}"), None))
            return self._send(202, {"ok": True})
        if self.path.startswith("/login"):
            TASKS.put(("login", {}, None))
            return self._send(202, {"ok": True})
        if self.path.startswith("/apply"):
            msg = email.message_from_bytes(b"Content-Type: " + self.headers.get("Content-Type", "").encode() + b"\r\n\r\n" + raw,
                                           policy=email.policy.HTTP)
            job, pdf_bytes, fname, cover_bytes, cover_name = {}, None, "resume.pdf", None, "cover_letter.pdf"
            for part in msg.iter_parts():
                name = part.get_param("name", header="content-disposition")
                if name == "job":
                    job = json.loads(part.get_content() if isinstance(part.get_content(), str) else part.get_content().decode())
                elif name == "cover":
                    cover_bytes = part.get_payload(decode=True)
                    cover_name = part.get_filename() or cover_name
                elif name == "resume":
                    pdf_bytes = part.get_payload(decode=True)
                    fname = part.get_filename() or fname
            if job.get("url") and not pdf_bytes and job.get("applyType") == "naukri":
                enqueue_apply(job, None)  # Naukri one-click sends your Naukri profile resume
                return self._send(202, {"ok": True, "queued": TASKS.qsize()})
            if not job.get("url") or not pdf_bytes:
                return self._send(400, {"ok": False, "error": "need job.url and resume"})
            safe = re.sub(r"[^\w .,()-]+", "-", job.get("fileName") or fname)[:120]
            pdf = RESUMES / (safe if safe.lower().endswith(".pdf") else safe + ".pdf")
            pdf.write_bytes(pdf_bytes)
            meta_set(job.get("id"), pdf=pdf.name, ats=job.get("ats", ""))
            try:
                art_save("resume", job.get("id"), job.get("jd", ""), pdf, {k: v for k, v in job.items() if not k.startswith("_")})
            except Exception as e:
                log("artifact save:", e)
            if cover_bytes:
                cv = RESUMES / re.sub(r"[^\w .,()-]+", "-", cover_name)[:120]
                cv.write_bytes(cover_bytes)
                job["_cover"] = str(cv)
            enqueue_apply(job, pdf)
            return self._send(202, {"ok": True, "queued": TASKS.qsize()})
        self._send(404, {"ok": False})


def main():
    if "--login" in sys.argv:
        TASKS.put(("login", {}, None))
        log("Opening the Job Agent Chrome profile. Sign in to LinkedIn and Naukri, then press Ctrl+C here.")
        worker()
        return
    if "--try" in sys.argv:
        url = sys.argv[sys.argv.index("--try") + 1]
        pdf = Path(sys.argv[sys.argv.index("--try") + 2]) if len(sys.argv) > sys.argv.index("--try") + 2 else None
        global report
        report = lambda job, status, note="", unanswered=None: log("REPORT", status, note, unanswered)
        b = Browser()
        b.apply({"id": "test", "url": url, "company": "Test", "role": "Test", "applyType": "other", "jd": ""}, pdf or next(RESUMES.glob("*.pdf")))
        input("Look at the browser, then press Enter to close…")
        return
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=start_all, daemon=True).start()   # after a restart: Docker, n8n and the renderer come up by themselves
    try:
        db_init()
        rec_recheck()
    except Exception as e:
        log("database:", e)
    progress_load()
    threading.Thread(target=progress_saver, daemon=True).start()
    threading.Thread(target=sent_watcher, daemon=True).start()
    threading.Thread(target=ai_resumer, daemon=True).start()
    threading.Thread(target=lambda: (time.sleep(15), journal_resume()), daemon=True).start()
    threading.Thread(target=autopilot_loop, daemon=True).start()
    def resume_batch():   # a Naukri batch cut short by a restart carries on
        try:
            b = json.loads(BATCH_FILE.read_text() or "{}")
        except Exception:
            b = {}
        if b.get("left"):
            time.sleep(20)
            ids = set(b["left"])
            todo = [j for j in naukri_batch_list() if j.get("id") in ids]
            if todo:
                log(f"resuming the Naukri batch: {len(todo)} job(s) left")
                naukri_batch(todo, by_autopilot=b.get("auto", False))
    threading.Thread(target=resume_batch, daemon=True).start()
    threading.Thread(target=posts_scheduler, daemon=True).start()
    srv = ThreadingHTTPServer((CONF.get("bind", "0.0.0.0"), PORT), Handler)
    log(f"apply helper listening on :{PORT}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
