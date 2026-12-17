#!/usr/bin/env python3
"""Turns the sample "Alex Sample" setup into the user's own.

  python3 scripts/personalize.py prepare   # secrets, user details into the installed files, ready-to-import workflows
  python3 scripts/personalize.py link      # attach the n8n credentials the user created (by type) to those workflows
  python3 scripts/personalize.py deploy    # import + publish both workflows, restart n8n, wait until it answers

Reads ~/job-hunter/my_details.json (see templates/my_details.example.json). Never prints secrets.
"""
import json, os, re, secrets, shutil, string, subprocess, sys, time, urllib.request, uuid
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
JH = Path.home() / "job-hunter"
READY = JH / "n8n"                       # personalised workflows waiting to be imported
DETAILS = JH / "my_details.json"
SECRETS = JH / ".secrets.json"
CONFIG = JH / "apply-bot" / "config.json"
WORKFLOWS = {"job_hunter.json": "Job Hunter (search + apply)", "copilot.json": "Job Application Co-pilot (Groq free)"}
CRED_TYPES = ["gmailOAuth2", "googleDocsOAuth2Api", "googleDriveOAuth2Api", "googleSheetsOAuth2Api", "groqApi", "telegramApi"]
SAMPLE_TERMS = ["Alex Sample", "Alex_Sample", "Acme Analytics", "Acme Talent Labs", "Beta Consulting", "Gamma AI", "Delta Advisory",
                "Atlas", "Example Institute of Technology", "your-handle", "your-profile", "90000 00000", "9000000000"]


def die(msg):
    sys.exit(f"✘ {msg}")


def load(p, default=None):
    try:
        return json.loads(Path(p).read_text())
    except FileNotFoundError:
        return default


def save(p, obj, private=False):
    Path(p).write_text(json.dumps(obj, indent=1, ensure_ascii=False) + "\n")
    if private:
        os.chmod(p, 0o600)


def docker(*args, check=True, capture=True):
    r = subprocess.run(["docker", *args], capture_output=capture, text=True)
    if check and r.returncode:
        die(f"docker {' '.join(args[:3])} failed: {(r.stderr or r.stdout)[-400:]}")
    return r


def rid(n=16):
    return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(n))


def details():
    d = load(DETAILS)
    if not d:
        die(f"{DETAILS} is missing. Copy templates/my_details.example.json there and fill it in.")
    need = ["first_name", "last_name", "phone", "linkedin_handle", "current_employer", "school", "sheet_id", "skills_doc_id",
            "telegram_chat_id", "ngrok_domain"]
    miss = [k for k in need if not str(d.get(k, "")).strip() or "CHANGE" in str(d.get(k, ""))]
    if miss:
        die("Fill these in my_details.json first: " + ", ".join(miss))
    if not str(d["telegram_chat_id"]).lstrip("-").isdigit():
        die("telegram_chat_id must be the numeric id from @userinfobot")
    return d


def substitutions(d, s):
    full = f'{d["first_name"]} {d["last_name"]}'.strip()
    file_prefix = re.sub(r"[^A-Za-z0-9]+", "_", full).strip("_")
    prev = list(d.get("previous_employers") or []) + ["", ""]
    ngrok = d["ngrok_domain"].replace("https://", "").replace("http://", "").strip("/")
    public = (d.get("public_url") or f"https://{ngrok}").rstrip("/")
    phone_digits = re.sub(r"\D", "", d["phone"])[-10:]
    pairs = [
        # secrets and ids
        ("CHANGE_ME_HUNT_KEY", s["hunt_key"]),
        ("CHANGE_ME_TELEGRAM_SECRET", s["telegram_secret"]),
        ("00000000-0000-4000-8000-000000000001", s["telegram_webhook"]),
        ("YOUR_GOOGLE_SHEET_ID", d["sheet_id"]),
        ("YOUR_SKILLS_DOC_ID", d["skills_doc_id"]),
        ("123456789", str(d["telegram_chat_id"])),
        ("https://YOUR-NGROK-DOMAIN.ngrok-free.dev", f"https://{ngrok}"),
        ("YOUR-NGROK-DOMAIN.ngrok-free.dev", ngrok),
        ("https://YOUR-WORKER.workers.dev", public),
        # identity
        ("Alex_Sample", file_prefix), ("ALEX SAMPLE", full.upper()), ("Alex Sample", full),
        ("linkedin.com/in/your-profile", f'linkedin.com/in/{d["linkedin_handle"]}'),
        ("your-handle.github.io", d.get("website") or f'{d.get("github_handle") or "your-handle"}.github.io'),
        ("github.com/your-handle", f'github.com/{d.get("github_handle") or ""}'.rstrip("/")),
        ("+91 90000 00000", d["phone"]), ("+91-9000000000", d["phone"].replace(" ", "-")), ("9000000000", phone_digits),
        # career (the Master resume is rewritten separately; these fix prompt text in other nodes)
        ("Acme Talent Labs", d.get("current_employer_former_name") or d["current_employer"]),
        ("Acme Analytics", d["current_employer"]),
        ("Beta Consulting", prev[0]), ("Gamma AI", prev[1]),
        ("Delta Advisory", d.get("previous_employer_former_name") or prev[0]),
        ("Example Institute of Technology", d["school"]),
    ]
    rx = [(r"\bAtlas\b", d.get("product_name") or "our product"), (r"\bAlex\b", d["first_name"]), (r"\bSample\b", d["last_name"])]
    return pairs, rx


def apply(text, pairs, rx):
    for a, b in pairs:
        text = text.replace(a, b)
    for a, b in rx:
        text = re.sub(a, b.replace("\\", "\\\\"), text)
    return text


def apply_obj(o, pairs, rx):
    """Substitute inside every string of a parsed JSON value (word boundaries then see real newlines, not "\\n")."""
    if isinstance(o, str):
        return apply(o, pairs, rx)
    if isinstance(o, list):
        return [apply_obj(x, pairs, rx) for x in o]
    if isinstance(o, dict):
        return {k: apply_obj(v, pairs, rx) for k, v in o.items()}
    return o


def prepare():
    d = details()
    s = load(SECRETS, {}) or {}
    s.setdefault("hunt_key", secrets.token_hex(16))
    s.setdefault("copilot_id", rid())
    s.setdefault("hunter_id", rid())
    s.setdefault("telegram_webhook", str(uuid.uuid4()))
    save(SECRETS, s, private=True)

    # workflows: new random ids per install; the Telegram secret n8n uses is "<workflow id>_<trigger node id>"
    READY.mkdir(parents=True, exist_ok=True)
    cop = json.loads((REPO / "n8n" / "copilot.json").read_text())
    trig = next(n for n in cop["nodes"] if n["type"].endswith("telegramTrigger"))
    s["telegram_secret"] = f'{s["copilot_id"]}_{trig["id"]}'
    save(SECRETS, s, private=True)
    pairs, rx = substitutions(d, s)

    review = {}
    for name, wid_key in (("job_hunter.json", "hunter_id"), ("copilot.json", "copilot_id")):
        w = json.loads((REPO / "n8n" / name).read_text())
        w["id"] = s[wid_key]
        w["active"] = False
        for n in w["nodes"]:
            if n["type"].endswith("telegramTrigger"):
                n["webhookId"] = s["telegram_webhook"]
            raw = json.dumps(n["parameters"], ensure_ascii=False)
            hits = [t for t in SAMPLE_TERMS if t in raw]
            if hits and n["name"] != "Master resume":
                review.setdefault(name, []).append(n["name"])
        w["nodes"] = apply_obj(w["nodes"], pairs, rx)
        (READY / name).write_text(json.dumps(w, ensure_ascii=False, indent=1) + "\n")

    # installed helper files
    targets = [JH / "apply-bot" / "apply_bot.py", JH / "apply-bot" / "dashboard.html", JH / "send_to_bot.sh", JH / "watchdog.sh",
               Path.home() / "job-agent-renderer" / "render_server.py"]
    ngrok_bin = shutil.which("ngrok") or "/opt/homebrew/bin/ngrok"
    for p in targets:
        if p.exists():
            p.write_text(apply(p.read_text(), pairs, rx))
    plist = Path.home() / "Library/LaunchAgents/com.jobagent.ngrok.plist"
    if plist.exists():
        plist.write_text(apply(plist.read_text(), pairs, rx).replace("/opt/homebrew/bin/ngrok", ngrok_bin))
    app = JH / "app"
    app.mkdir(exist_ok=True)
    for f in ("start.sh", "stop.sh", "status.sh", "main.applescript"):
        (app / f).write_text(apply((REPO / "app" / f).read_text(), pairs, rx))
    shutil.copy(REPO / "CLAUDE.md", app / "CLAUDE.md")

    cfg = load(CONFIG, {}) or {}
    cfg.update(hunt_key=s["hunt_key"], telegram_secret=s["telegram_secret"], telegram_webhook=s["telegram_webhook"],
               owner_chat_id=int(d["telegram_chat_id"]))
    save(CONFIG, cfg, private=True)

    print(f"✔ Workflows ready in {READY} (ids {s['hunter_id']}, {s['copilot_id']})")
    print("✔ Helper, scripts, LaunchAgent and app scripts personalised; config.json has the keys (not shown)")
    print("→ Next: rewrite the 'Master resume' node in", READY / "copilot.json")
    if review:
        print("→ Then review the wording in these nodes (they described the sample person's career):")
        for f, names in review.items():
            print(f"   {f}: " + ", ".join(names))
    print("  Run `python3 scripts/personalize.py check` when done.")


def check():
    left = []
    for name in WORKFLOWS:
        p = READY / name
        if not p.exists():
            die("Run prepare first.")
        w = json.loads(p.read_text())
        for n in w["nodes"]:
            raw = json.dumps(n["parameters"], ensure_ascii=False)
            for t in SAMPLE_TERMS + ["YOUR_", "CHANGE_ME", "you@example.com"]:
                if t in raw and not (t == "you@example.com" and n["name"] in ("Owner assistant", "Admin command")):
                    left.append(f"{name} › {n['name']}: {t}")
    print("\n".join(left) if left else "✔ No sample details or placeholders left")
    return not left


def link():
    tmp = "/tmp/jobagent_creds.json"
    docker("exec", "n8n", "n8n", "export:credentials", "--all", f"--output={tmp}")
    local = JH / ".creds_tmp.json"
    try:
        docker("cp", f"n8n:{tmp}", str(local))
        creds = json.loads(local.read_text())
    finally:
        docker("exec", "-u", "root", "n8n", "rm", "-f", tmp, check=False)
        local.unlink(missing_ok=True)
    by_type = {}
    for c in creds:
        by_type.setdefault(c["type"], []).append({"id": c["id"], "name": c["name"]})
    problems = [f"{t}: {'none' if not by_type.get(t) else 'more than one'}" for t in CRED_TYPES if len(by_type.get(t, [])) != 1]
    if problems:
        die("Need exactly one n8n credential of each type. " + "; ".join(problems))
    for name in WORKFLOWS:
        p = READY / name
        w = json.loads(p.read_text())
        for n in w["nodes"]:
            for t, ref in (n.get("credentials") or {}).items():
                if t in by_type:
                    n["credentials"][t] = dict(by_type[t][0])
        p.write_text(json.dumps(w, ensure_ascii=False, indent=1) + "\n")
    print("✔ Credentials linked: " + ", ".join(f"{t} → {by_type[t][0]['name']}" for t in CRED_TYPES))


def deploy():
    if not check():
        die("Fix the items above before deploying.")
    s = load(SECRETS)
    for name, key in (("job_hunter.json", "hunter_id"), ("copilot.json", "copilot_id")):
        w = json.loads((READY / name).read_text())
        if any("id" not in ref for n in w["nodes"] for ref in (n.get("credentials") or {}).values()):
            die("Run link first (credentials are not attached).")
        docker("cp", str(READY / name), f"n8n:/tmp/{name}")
        docker("exec", "-u", "root", "n8n", "chmod", "644", f"/tmp/{name}")
        docker("exec", "n8n", "n8n", "import:workflow", f"--input=/tmp/{name}")
        if docker("exec", "n8n", "n8n", "publish:workflow", f"--id={s[key]}", check=False).returncode:
            docker("exec", "n8n", "n8n", "update:workflow", f"--id={s[key]}", "--active=true")   # older n8n
        docker("exec", "-u", "root", "n8n", "rm", "-f", f"/tmp/{name}", check=False)
    docker("restart", "n8n")
    req = urllib.request.Request("http://localhost:5678/webhook/hunt-list", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json", "x-hunt-key": s["hunt_key"]})
    for _ in range(40):
        time.sleep(3)
        try:
            if urllib.request.urlopen(req, timeout=40).status == 200:
                print("✔ Both workflows imported, published and answering")
                return
        except Exception:
            pass
    die("n8n did not answer on /webhook/hunt-list within 2 minutes. Check `docker logs n8n`.")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    {"prepare": prepare, "check": check, "link": link, "deploy": deploy}.get(cmd, lambda: sys.exit(__doc__))()
