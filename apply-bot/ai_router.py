"""AI router: one OpenAI-style endpoint for n8n that spreads the work across free AI providers.

n8n keeps asking for the Groq models it always used (gpt-oss-120b, gpt-oss-20b, qwen). Each request is sent to the
first provider in that model's route that still has free room; on a limit (429), an outage or a timeout it moves on to
the next one. Groq's own key comes in with each request; the other keys live in ~/job-hunter/.ai_keys.json (never in code).
Per-provider request counts are kept in logs/ai_router.json, so the limits survive restarts.
"""
import json, re, threading, time, urllib.request, urllib.error
from pathlib import Path

HOME = Path.home() / "job-hunter"
KEYS_FILE = HOME / ".ai_keys.json"
CONF_FILE = HOME / "ai_providers.json"
STATS_FILE = HOME / "logs" / "ai_router.json"

BASE = {
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    "mistral": "https://api.mistral.ai/v1/chat/completions",
    "nvidia": "https://integrate.api.nvidia.com/v1/chat/completions",
}
NAMES = {"groq": "Groq", "gemini": "Gemini", "mistral": "Mistral", "nvidia": "NVIDIA"}

# Which provider serves which kind of work, in order. "*" = the model n8n asked for (on Groq).
# Light, high-volume jobs (scoring, ATS keywords, emails) go to Gemini Flash-Lite first so they don't eat Groq's requests.
DEFAULT_CONF = {
    "routes": {
        "openai/gpt-oss-120b": [["groq", "*"], ["nvidia", "openai/gpt-oss-120b"], ["mistral", "mistral-medium-latest"]],
        "qwen": [["groq", "*"], ["nvidia", "qwen/qwen3-235b-a22b"], ["mistral", "mistral-medium-latest"]],
        "openai/gpt-oss-20b": [["gemini", "gemini-flash-lite-latest"], ["groq", "*"], ["mistral", "mistral-small-latest"], ["nvidia", "openai/gpt-oss-20b"]],
        "default": [["groq", "*"], ["nvidia", "openai/gpt-oss-120b"], ["mistral", "mistral-medium-latest"]],
    },
    # our own ceilings, a little under each provider's limit so we move on before getting refused
    "limits": {
        "groq": {"rpm": 9, "rpd": 95},
        "gemini": {"rpm": 12, "rpd": 480},
        "mistral": {"rpm": 50, "rpd": 5000},
        "nvidia": {"rpm": 35, "rpd": 950},
    },
}
GROQ_OLD = {"rpm": 28, "rpd": 950}           # Groq's limits until the 14 Dec 2026 cut
GROQ_CUT = time.mktime((2026, 12, 14, 0, 0, 0, 0, 0, -1))

LOCK = threading.Lock()
_stats = None


def _load(p, default):
    try:
        return json.loads(p.read_text())
    except Exception:
        return default


def conf():
    c = json.loads(json.dumps(DEFAULT_CONF))
    u = _load(CONF_FILE, {})
    for k in ("routes", "limits"):
        c[k].update(u.get(k) or {})
    if time.time() < GROQ_CUT and "groq" not in (u.get("limits") or {}):
        c["limits"]["groq"] = dict(GROQ_OLD)
    return c


def keys():
    k = _load(KEYS_FILE, {})
    return {p: str(v).strip() for p, v in k.items() if isinstance(v, str) and len(v.strip()) > 10 and "paste" not in v.lower()}


def stats():
    global _stats
    if _stats is None:
        _stats = _load(STATS_FILE, {})
        _stats.setdefault("calls", {})      # "provider|model" -> [timestamps of the last 24 h]
        _stats.setdefault("cool", {})       # "provider|model" -> refused until (epoch)
        _stats.setdefault("tokens", {})     # "provider|model" -> [[t, tokens], ...] last 24 h
        _stats.setdefault("fails", {})
    return _stats


def _save():
    try:
        STATS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_stats))
        tmp.replace(STATS_FILE)
    except Exception:
        pass


def _prune(now):
    s = stats()
    for k in list(s["calls"]):
        s["calls"][k] = [t for t in s["calls"][k] if now - t < 86400]
    for k in list(s["tokens"]):
        s["tokens"][k] = [x for x in s["tokens"][k] if now - x[0] < 86400]
    for k in list(s["cool"]):
        if s["cool"][k] < now:
            del s["cool"][k]


def _room(prov, model, lim, now):
    """True if this provider/model may take one more request now (and reserves it)."""
    s = stats()
    key = f"{prov}|{model}"
    if s["cool"].get(key, 0) > now or s["cool"].get(prov, 0) > now:
        return False
    calls = s["calls"].get(key, [])
    if len([t for t in calls if now - t < 60]) >= lim.get("rpm", 1e9):
        return False
    if len(calls) >= lim.get("rpd", 1e9):
        return False
    s["calls"].setdefault(key, []).append(now)
    return True


def _route_for(model):
    c = conf()
    r = c["routes"]
    m = (model or "").lower()
    route = r.get(model) or (r["qwen"] if m.startswith("qwen") else r["default"])
    return [(p, model if mm == "*" else mm) for p, mm in route], c["limits"]


def _clean(body, prov, model):
    b = dict(body)
    b["model"] = model
    if prov != "groq":
        for k in ("reasoning_effort", "include_reasoning", "reasoning_format", "service_tier", "compound_custom"):
            b.pop(k, None)
        if "max_completion_tokens" in b:
            b["max_tokens"] = b.pop("max_completion_tokens")
        if prov == "mistral":
            if "seed" in b:
                b["random_seed"] = b.pop("seed")
            b.pop("user", None)
        if prov == "gemini":
            for k in ("seed", "user", "frequency_penalty", "presence_penalty", "logprobs", "top_logprobs"):
                b.pop(k, None)
    return b


def _cooldown_from(prov, code, text, headers):
    """How long to leave a provider alone after a refusal."""
    ra = headers.get("retry-after") if headers else None
    try:
        if ra:
            return max(5.0, float(ra))
    except Exception:
        pass
    m = re.search(r"try again in (?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", text or "")
    if m and any(m.groups()):
        return int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + float(m.group(3) or 0) + 5
    if re.search(r"per day|\(RPD\)|\(TPD\)|daily|quota", text or "", re.I):
        return 3600.0
    if code == 503 or "high demand" in (text or "").lower():
        return 600.0                  # an overloaded model stays overloaded for a while
    if code == 599:
        return 300.0                  # timed out
    return 60.0 if code == 429 else 120.0


def _post(url, key, body, timeout):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + key,
                                          "User-Agent": "job-agent-router"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), dict((k.lower(), v) for k, v in r.headers.items())
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict((k.lower(), v) for k, v in (e.headers or {}).items())


def complete(body, groq_key, log=print):
    """Run one chat completion; when every provider is only briefly limited (under a minute), wait and try again."""
    t0 = time.time()
    for rnd in range(3):
        code, raw = _complete_once(body, groq_key, log)
        if code == 200 or code not in (429, 503, 598, 599):
            return code, raw
        route, _ = _route_for(str(body.get("model") or ""))
        with LOCK:
            cool = stats()["cool"]
            now = time.time()
            waits = [max(cool.get(f"{p}|{m}", 0), cool.get(p, 0)) - now for p, m in route]
        wait = max(1.0, min(waits) if waits else 30.0)
        if wait > 60 or time.time() - t0 + wait > 120:
            return code, raw
        log(f"ai router: every provider is briefly limited; waiting {int(wait)}s and trying again")
        time.sleep(wait + 1)
    return code, raw


def _complete_once(body, groq_key, log=print):
    """Run one chat completion through the route. Returns (status, response bytes)."""
    want = str(body.get("model") or "")
    route, limits = _route_for(want)
    k = keys()
    if groq_key:
        k["groq"] = groq_key
    start = time.time()
    budget = 150.0
    first_groq_err = None
    last = (503, json.dumps({"error": {"message": "No AI provider has free room right now.", "type": "rate_limit"}}).encode())
    for prov, model in route:
        if prov not in k:
            continue
        left = budget - (time.time() - start)
        if left < 15:
            break
        with LOCK:
            now = time.time()
            _prune(now)
            ok = _room(prov, model, limits.get(prov, {}), now)
            _save()
        if not ok:
            continue
        if prov == "groq" and len(json.dumps(body.get("messages") or [])) / 3.6 + int(body.get("max_completion_tokens") or body.get("max_tokens") or 0) > 7800:
            continue                  # Groq's free tier takes at most ~8k tokens per request: don't even try a bigger one
        b = _clean(body, prov, model)
        try:
            code, raw, hdr = _post(BASE[prov], k[prov], b, timeout=min(left - 5, 110 if "120b" in want or want.startswith("qwen") else 70))
        except Exception as e:
            code, raw, hdr = 599, json.dumps({"error": {"message": f"{prov}: {e}"}}).encode(), {}
        text = raw[:2000].decode("utf-8", "replace")
        if code == 200:
            try:
                j = json.loads(raw)
                ch = (j.get("choices") or [{}])[0]
                content = ((ch.get("message") or {}).get("content") or "")
                if not str(content).strip() and not (ch.get("message") or {}).get("tool_calls"):
                    raise ValueError("empty answer")
                if "\ufffd" in str(content):
                    raise ValueError("garbled characters in the answer")
                if prov != "groq":
                    j["model"] = f"{prov}:{model}"
                u = j.get("usage") or {}
                with LOCK:
                    stats()["tokens"].setdefault(f"{prov}|{model}", []).append([time.time(), int(u.get("total_tokens") or 0)])
                    _save()
                if prov != route[0][0] or model != route[0][1]:
                    log(f"ai router: {want} answered by {NAMES[prov]} {model}")
                return 200, json.dumps(j).encode()
            except Exception as e:
                code, text = 598, f"{prov}: bad answer ({e})"
                raw = json.dumps({"error": {"message": text}}).encode()
        # refused or broken: leave it alone for a while and try the next one
        with LOCK:
            s = stats()
            if code in (401, 402, 403):
                if prov != "groq":        # Groq's key comes with each request, so a bad one says nothing about the next
                    s["cool"][prov] = time.time() + 3600
            elif "too large" in text.lower():
                pass                      # only this request is too big for that model; smaller ones still fit
            elif code in (429, 413) or code >= 500:
                s["cool"][f"{prov}|{model}"] = time.time() + (_cooldown_from(prov, code, text, hdr) if code != 413 else 30)
            elif code == 400 and prov != "groq":
                s["cool"][f"{prov}|{model}"] = time.time() + 600    # likely a model name or option it doesn't take
            s["fails"][prov] = {"at": time.time(), "code": code, "msg": text[:200]}
            _save()
        log(f"ai router: {NAMES.get(prov, prov)} {model} refused ({code}): {text[:140]}")
        if prov == "groq" and first_groq_err is None:
            first_groq_err = (code, raw)
        last = (code, raw)
        if code == 400 and prov == "groq" and "rate" not in text.lower():
            return code, raw          # a real problem with the request itself: no point sending it elsewhere
    # nothing worked: hand back Groq's own error when there was one, so n8n's limit handling still works
    return first_groq_err or last


def summary():
    """Requests and tokens per provider in the last 24 h, with our ceilings, for the dashboard."""
    with LOCK:
        now = time.time()
        _prune(now)
        s = stats()
        lim = conf()["limits"]
        have = set(keys()) | {"groq"}
        out = {}
        for key, calls in s["calls"].items():
            prov, model = key.split("|", 1)
            o = out.setdefault(prov, {"name": NAMES.get(prov, prov), "requests": 0, "tokens": 0, "rpd": lim.get(prov, {}).get("rpd"), "models": {}})
            o["requests"] += len(calls)
            o["models"][model] = len(calls)
        for key, tk in s["tokens"].items():
            prov = key.split("|", 1)[0]
            if prov in out:
                out[prov]["tokens"] += sum(x[1] for x in tk)
        # every backup model in the routes, with what it does, so the dashboard can list them even before first use
        what = {"openai/gpt-oss-120b": "resume writer", "qwen": "resume reviewer", "openai/gpt-oss-20b": "scores jobs · ATS keywords · emails", "default": ""}
        plan = {}
        for rk, route in conf()["routes"].items():
            for i, (prov, model) in enumerate(route):
                if prov == "groq" or not what.get(rk):
                    continue
                role = ("First choice: " if i == 0 else "Backup ") + what[rk]
                e = plan.setdefault(f"{prov}|{model}", {"prov": prov, "name": NAMES.get(prov, prov), "model": model, "roles": []})
                if role not in e["roles"]:
                    e["roles"].append(role)
        for key, e in plan.items():
            e["requests"] = len(s["calls"].get(key, []))
            e["tokens"] = sum(x[1] for x in s["tokens"].get(key, []))
            e["rpd"] = lim.get(e["prov"], {}).get("rpd")
            e["connected"] = e["prov"] in have
            c2 = max(s["cool"].get(key, 0), s["cool"].get(e["prov"], 0))
            e["paused_until"] = c2 if c2 > now else 0
            ts = s["calls"].get(key, [])
            e["last"] = max(ts) if ts else 0
        out["_plan"] = list(plan.values())
        for prov in BASE:
            o = out.setdefault(prov, {"name": NAMES[prov], "requests": 0, "tokens": 0, "rpd": lim.get(prov, {}).get("rpd"), "models": {}})
            o["connected"] = prov in have
            cool = max([v for k2, v in s["cool"].items() if k2 == prov or k2.startswith(prov + "|")] or [0])
            o["paused_until"] = cool if cool > now else 0
            f = s["fails"].get(prov)
            if f and now - f["at"] < 3600:
                o["last_error"] = f"{f['code']}: {f['msg'][:120]}"
        return out
