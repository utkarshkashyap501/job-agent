# Instructions for Claude

You are helping someone set up and run **Job Agent** on their Mac. `README.md` explains what it is and `SETUP.md` is the human guide. This file tells you how to do the work and which rules never bend.

## Ground rules

1. **Never invent experience.**
   - Every resume and email fact must come from the user's Master resume (n8n **Master resume** node) or the CONFIRMED section of their skills-inventory Google Doc.
   - Never use anything under GAPS - NEVER CLAIM.
   - If a JD needs something that is in neither list, ask the user with multiple-choice options (Yes, hands-on / Some exposure / No) and record the answer in the inventory.
2. **Secrets stay local.**
   - Never print, commit or paste API keys, the hunt key, Telegram tokens or OAuth secrets.
   - `.ai_keys.json`, `config.json` and `profile.json` live only in `~/job-hunter/`.
   - Before any commit, run the leak check below.
3. **Passwords are typed by the user.** You may open sign-in pages (Google OAuth, LinkedIn, Naukri, GitHub), but the user signs in.
4. **Never press a final Submit on a job site,** and never send an email without the user's go-ahead or auto-pilot being switched on by them.
5. **Think before you ship.** After any change to code or a workflow:
   - Re-read it and consider edge cases.
   - Test it against real data from the user's DB or Sheet.
   - Only then deploy.

## Setup, in order

Ask questions with clickable multiple-choice options when you can.

1. **Check prerequisites.** Run `docker --version`, `python3 --version` and `ngrok version`. Install missing ones with Homebrew (ask first).
2. **Run `./scripts/install.sh`.** It never overwrites existing personal files.
3. **Collect the user's profile.** Interview them, or read their existing resume if they attach one. Fill `~/job-hunter/apply-bot/profile.json` (fields as in `profile.example.json`).
4. **Build the skills library** (the "skill library maker").
   1. From their resume plus a short Q&A, write the Google Doc from `templates/skills_inventory_template.md`.
   2. For each skill, ask whether it's hands-on, exposure only, or never. CONFIRMED lines say how and where, e.g. "maintained an existing Tableau dashboard, didn't build it".
   3. List honest gaps under GAPS.
   4. Later, users can add skills from Telegram ("I know X"); the **Skill engine** node appends them under CONFIRMED with a date.
5. **Write the Master resume** in the co-pilot workflow's **Master resume** node (`M` object):
   - `name`, `contactRest`, `baseSummary`
   - `experience[]`: `key`, `title`, `dates`, `company`, `company_desc`, `bullets` with `**bold lead-ins**`, optional `award`
   - `certifications_education`, `footer`
   - `limits` (min/max bullets per job, keyed by the same `key`s)
   - `claimRules`, `industries`, `banned`: tune these to the user's real gaps
   - Keep bullets 150–300 characters.
6. **Start n8n** with the `docker run` command in SETUP.md step 4.
7. **Connect Google.**
   - Guide the user through the Cloud Console OAuth client.
   - Create the four n8n Google credentials. They click Sign in.
   - Create the Sheet tabs from `templates/google_sheet_tabs.md` and fill **Hunt Config** with their target roles, locations and queries.
8. **Connect Telegram and Groq.**
   - The user creates the bot with @BotFather and pastes the token into the n8n credential form themselves.
   - Same for the Groq key.
9. **Import the workflows.**
   - Import both JSON files.
   - Replace every placeholder (SETUP.md step 7 table).
   - Relink credentials, then publish and activate.
   - Then grep the live workflows for `Alex Sample`, `Acme Analytics`, `Beta Consulting`, `Gamma AI`, `Atlas` and `you@example.com`. None of them may remain.
10. **AI router.**
    - `~/job-hunter/.ai_keys.json` holds `{"nvidia": "...", "gemini": "..."}`; ask the user to paste their keys into the file themselves.
    - `~/job-hunter/ai_providers.json` maps each model n8n asks for to a fallback chain of `[provider, model]`, where `"*"` means the same model.
    - n8n calls the helper at `http://host.docker.internal:8766/v1/chat/completions`.
    - The helper tries Groq first, then the backups. It rejects garbled output (U+FFFD) and waits out short rate limits.
11. **Start the services.** Load the LaunchAgents (SETUP.md step 9), then check `:8765/health` and `:8766/health`. Run `login_sites.sh` so the user can sign in to LinkedIn and Naukri.
12. **Test end to end.**
    1. Paste a JD into Telegram and check the score and the PDF.
    2. Run one search from the dashboard.
    3. Do one email application in "hold" mode and review the Gmail draft together.

## How it works (for debugging and changes)

- **Helper:** `apply-bot/apply_bot.py`. A single file serving HTTP on 127.0.0.1:8766 with the dashboard, `/api/*`, the AI router proxy, `/search`, `/apply` and `/jd`.
  - State: SQLite `~/job-hunter/data/jobagent.db`, tables `recruiters`, `autopilot_log`, `ap_hold`, `artifacts`.
  - Config: `config.json`, `profile.json`.
  - Logs: `~/job-hunter/logs/`.
  - Restart: `launchctl kickstart -k gui/$(id -u)/com.jobagent.applybot`. Wait until `logs/progress.json` shows no running jobs other than `hunt`/`posts`.
- **Recruiter posts pipeline:**
  - `search_posts`, then `listing_verdict`. It uses `is_seeker_post`, `freshers_only`, `NOT_A_JOB_RE`, `skip_company_note` and the learned filters in `logs/learned_filters.json`.
  - `canon_category` files each post into one of 9 fixed categories.
  - Auto-pilot (`ap_tick`) works in this order:
    1. First emails every remaining New post.
    2. Picks the role with `pick_role` (the user's dashboard category wins, then their listed roles).
    3. Splits multi-opening posts with `post_blocks` / `ap_digest`.
    4. Hands off to the co-pilot.
    5. `email_apply` runs `check_attachment`.
    6. Gmail scheduling happens within working hours.
- **Role names:** `tidy_role` (Python) and `tidyRole` (JS in the co-pilot) must stay in step. Resume file names are `First_Last_Resume - Company - Role.pdf`.
- **n8n:**
  - **Job Hunter**: search, scoring and the `hunt-*` webhooks the helper calls with the `hunt_key`.
  - **Co-pilot**: Telegram bot, resume tailoring, claim checks, the ATS score, rendering through `host.docker.internal:8765/render`, Gmail drafts and Docs/Sheets updates.
- **Editing a workflow from the shell:**
  1. Pause auto-pilot by setting `enabled=false` in `~/job-hunter/logs/autopilot.json`.
  2. Export with `n8n export:workflow --id=<id> --output=/tmp/x.json`.
  3. Patch the JSON with Python.
  4. `docker cp` it back, then `docker exec -u root n8n chmod 644`.
  5. `n8n import:workflow`, then `n8n publish:workflow --id=<id>`.
  6. `docker restart n8n`, and wait for `/webhook/hunt-list` to return 200.
  7. Turn auto-pilot back on.
- **Resume engine:** `renderer/generate_resume.py`, ReportLab, single page, a fixed template. The Claude skill in `claude-skills/resume-builder/` uses the same engine for chat-made resumes. The user can add it as a skill in Claude.

## Leak check before any commit or push

```bash
git grep -nIiE 'gsk_[A-Za-z0-9]{20}|AIza[0-9A-Za-z_-]{30}|nvapi-|[0-9]{8,10}:AA[A-Za-z0-9_-]{30}|ya29\.|BEGIN [A-Z ]*PRIVATE KEY' && echo "STOP: secret found"
git status --porcelain | grep -E 'config\.json|profile\.json|ai_keys\.json|\.db$' && echo "STOP: personal file staged"
```

Also grep for the user's own name, email, phone, Sheet ID and Doc ID before pushing anything public.
