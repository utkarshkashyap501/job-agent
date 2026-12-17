# Job Agent: instructions for Claude

This folder is a complete AI job-application agent for macOS. The person downloaded it as a ZIP from GitHub, unzipped it, and opened the folder with Claude (Claude Code, or a Claude chat connected to this folder). **Your job is to set it up for them end to end.** They should only have to do the parts that need their own hands: signing in, pasting their own keys, and answering your questions.

## What it is

The agent runs on the person's Mac:

- **What it does:** finds jobs and recruiter posts, scores each one against the person's real experience, tailors a one-page PDF resume, and applies by email, Naukri 1-click or LinkedIn Easy Apply. They approve things on Telegram or on a local dashboard, or switch on auto-pilot.
- **n8n** (in Docker, port 5678) runs two workflows:
  - `n8n/job_hunter.json`: search, scoring and the `hunt-*` webhooks.
  - `n8n/copilot.json`: the Telegram bot, resume tailoring, claim checks, ATS score, Gmail drafts, and Docs/Sheets updates.
- **Apply helper** `apply-bot/apply_bot.py` (port 8766):
  - The dashboard, auto-pilot and recruiter-post search.
  - Browser automation with Playwright.
  - The AI router `ai_router.py`, which sends AI calls to Groq first, then NVIDIA, then Gemini.
- **Resume renderer** `renderer/` (port 8765): ReportLab, a single fixed template.
- **LaunchAgents** in `launchd/` keep everything running.
- **Mac app** in `app/`: start / stop / status.
- **Sample persona.** The files ship with a made-up person, "Alex Sample", whose employers are Acme Analytics, Beta Consulting and Gamma AI, school Example Institute of Technology, product "Atlas". `scripts/personalize.py` replaces all of it with the person's real details.

## Rules that never bend

1. **Never invent experience.**
   - Resume and email facts come only from the person's Master resume and the CONFIRMED section of their skills Doc.
   - Never use anything under GAPS - NEVER CLAIM.
   - When unsure, ask with multiple-choice options (Yes, hands-on / Some exposure / No) and record the answer.
2. **Secrets stay secret.**
   - Never print, echo or paste API keys, bot tokens, OAuth secrets, the hunt key or the contents of `~/job-hunter/.secrets.json` or `.ai_keys.json`.
   - The person types their own keys into n8n forms or into files you open for them.
3. **The person signs in.** Open sign-in pages for Google, n8n, ngrok, Telegram, LinkedIn and Naukri, but never type their passwords.
4. **Never press a final Submit on a job site.** Never send an email for them unless they say so or have switched on auto-pilot.
5. **Ask before installing software,** and before anything that can't be undone.
6. **Ask well.** Use clickable multiple-choice questions where you can, a few at a time.
7. **Think before you ship.** After any change, re-read it, consider edge cases, test it, and only then deploy.

## Setup: do these in order

Keep a task list so the person can see progress. Tick each step only after you have checked it worked.

### 1. Prepare the folder
```bash
cd "<this folder>"                      # e.g. ~/Downloads/job-agent-main
xattr -dr com.apple.quarantine . 2>/dev/null; chmod +x scripts/*.sh scripts/*.py apply-bot/*.sh renderer/*.sh app/*.sh
```
If they're on Windows or Linux, tell them it needs a Mac. The helper uses macOS Keychain, Vision OCR and LaunchAgents.

### 2. Prerequisites
1. Check `brew --version`, `docker --version`, `python3 --version` (3.10+) and `ngrok version`.
2. With their OK, install what's missing: `brew install --cask docker`, `brew install ngrok python@3.12`.
3. Have them open Docker Desktop once.
4. Set `OpenUIOnStartupDisabled` to true in `~/Library/Group Containers/group.com.docker/settings-store.json`, so Docker doesn't pop a window on each start.

### 3. Learn about the person
Ask them to attach their current resume (PDF or Word) if they have one. Then ask what you still need:

- target roles
- preferred locations and remote preference
- notice period, current and expected pay
- addresses for application forms
- certifications, years per key skill
- past employers (for "have you worked here before?" form questions)

### 4. Install
```bash
./scripts/install.sh
```
This copies everything to `~/job-hunter/` and `~/job-agent-renderer/`, renders the LaunchAgents, and creates the Python venv with Playwright and Chromium. It never overwrites existing personal files.

Then fill in `~/job-hunter/apply-bot/profile.json` from what you learned, keeping the shape of `apply-bot/profile.example.json`. It includes `past_employers`.

### 5. Skills library (the skill library maker)
This Google Doc is the agent's source of truth for what the person can honestly claim.

1. From their resume, draft a skills list.
2. Go through it with them in batches of multiple-choice questions: "Yes, hands-on" / "Some exposure, not hands-on" / "No".
3. Write CONFIRMED lines that say how and where, e.g. "SQL for ad-hoc reporting at Zeta Corp (not a data engineer)". Put the "No" answers and the usual over-claims (MBA, SAFe, test automation, quota ownership, and so on) under GAPS.
4. Use the exact headings in `templates/skills_inventory_template.md`.
5. Get it into a Google Doc:
   - If a Google Docs or Drive connector is available, create the Doc yourself.
   - Otherwise, save the text as a `.md` file in this folder and have them paste it into a new Google Doc.
6. Keep its ID: the long part of the URL between `/d/` and `/edit`.

### 6. Google Sheet
1. Have them upload `templates/job_agent_sheet.xlsx` to Google Drive and open it with Google Sheets, or create it with a Sheets connector. It already has every tab and header.
2. Save it as a Google Sheet (File → Save as Google Sheets) and keep its ID.
3. Fill the **Hunt Config** tab with their target roles, locations, search queries and exclusions. Formats are in `templates/google_sheet_tabs.md`.

### 7. n8n
```bash
docker run -d --name n8n --restart unless-stopped -p 5678:5678 \
  -e GENERIC_TIMEZONE="Asia/Kolkata" -e TZ="Asia/Kolkata" -e N8N_DEFAULT_BINARY_DATA_MODE=filesystem \
  -e WEBHOOK_URL="https://<their-ngrok-domain>/" --add-host host.docker.internal:host-gateway \
  -v n8n_data:/home/node/.n8n docker.n8n.io/n8nio/n8n
```
Use their own time zone. You'll get the ngrok domain in step 8; if you don't have it yet, do step 8 first.

Have them open http://localhost:5678 and create the owner account.

### 8. Accounts the person sets up (guide them click by click)
- **ngrok.**
  1. Sign up and copy the authtoken.
  2. Have them run `ngrok config add-authtoken …` themselves.
  3. Claim the free static domain under Domains.
- **Telegram.**
  1. @BotFather → `/newbot`; they keep the token.
  2. @userinfobot gives their numeric chat id.
- **Groq.** Create a free API key at console.groq.com.
- **Optional backups.** Keys from NVIDIA (build.nvidia.com) and Google AI Studio. Open `~/job-hunter/.ai_keys.json` for them to paste into: `{"nvidia": "...", "gemini": "..."}`.
- **Google OAuth.**
  1. In Google Cloud Console, create a project and enable the Gmail, Sheets, Docs and Drive APIs.
  2. Set up the OAuth consent screen as External and add them as a test user.
  3. Create an OAuth client of type Web application with redirect URI `http://localhost:5678/rest/oauth2-credential/callback`.
- **n8n credentials.** In n8n → Credentials they create exactly one of each and click Sign in / Save:
  - Gmail OAuth2
  - Google Sheets OAuth2
  - Google Docs OAuth2
  - Google Drive OAuth2
  - Groq (their key)
  - Telegram (their bot token)

  > Google's Testing mode expires these sign-ins about every 7 days. When n8n says one "needs to be reconnected", they open it and click Reconnect. Publishing the OAuth app removes the limit.

### 9. Personalise and deploy the workflows
1. Copy `templates/my_details.example.json` to `~/job-hunter/my_details.json` and fill it in from what you know: name, phone, LinkedIn handle, employers, school, Sheet ID, Doc ID, Telegram chat id, ngrok domain.
2. Run:
   ```bash
   python3 scripts/personalize.py prepare
   ```
   This generates the hunt key, Telegram secret and fresh workflow IDs, stored privately in `~/job-hunter/.secrets.json`. It also personalises the installed helper and scripts, and writes ready-to-import workflows to `~/job-hunter/n8n/`.
3. **Rewrite the Master resume.** It's the `Master resume` node in `~/job-hunter/n8n/copilot.json`: its `jsCode` defines `const M = {...}`. Edit that JSON string with Python; never hand-type the whole file. Rebuild `M` from their real resume:
   - `name`, `contactRest` (phone, email, LinkedIn, site), `baseSummary`
   - `experience[]`: one entry per job with `key` (short id), `title`, `dates`, `company`, `company_desc`, optional `award`, and `bullets` (150–300 characters each, starting with a `**bold lead-in**`, only true facts)
   - `limits`: `{key: [min, max]}` bullets per job, using the same keys
   - `certifications_education`: `[{left, right}]`
   - `footer`
   - `claimRules`, `industries`, `banned`: tune these to their honest gaps
4. **Review the other flagged nodes.** `prepare` lists them; they carried the sample person's career. Check that names, employers and pronouns (the prompts say "he/him") read correctly for this person, and fix them the same way.
5. Run `python3 scripts/personalize.py check` until it says nothing is left.
6. Run `python3 scripts/personalize.py link`. It attaches their n8n credentials and needs exactly one of each type.
7. Run `python3 scripts/personalize.py deploy`. It imports, publishes and restarts n8n, then waits until the workflows answer.

### 10. Start everything
```bash
for a in renderer applybot ngrok caffeinate watchdog; do launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jobagent.$a.plist; done
sleep 15; curl -s http://127.0.0.1:8765/health; curl -s http://127.0.0.1:8766/health
~/job-hunter/apply-bot/login_sites.sh      # they sign in to LinkedIn and Naukri in the window that opens
```

Optional Mac app (the scripts were already personalised into `~/job-hunter/app/`):
```bash
osacompile -o "/Applications/Job Agent.app" ~/job-hunter/app/main.applescript
cp ~/job-hunter/app/{start.sh,stop.sh,status.sh,CLAUDE.md} "/Applications/Job Agent.app/Contents/Resources/"
codesign --force --deep -s - "/Applications/Job Agent.app"
```

### 11. Test with them, then hand over
1. They send `/start` to their bot, then paste a job description. It should reply with a fit score and a tailored PDF.
2. Open http://127.0.0.1:8766 and run one search together.
3. Do one email application in hold mode and look at the Gmail draft together.
4. Turn on auto-pilot in the dashboard only when they're happy with the results.

Finish by telling them:
- where the dashboard is
- how to start and stop the agent (the app)
- that a Google "reconnect" is needed about weekly
- that they can add skills from Telegram ("I know X"); the Skill engine adds them under CONFIRMED

## Running and fixing it later

| Need | What to do |
|---|---|
| Helper logs | `~/job-hunter/logs/apply-bot.log`; state is in `~/job-hunter/data/jobagent.db` |
| Restart the helper | `launchctl kickstart -k gui/$(id -u)/com.jobagent.applybot`. First check that `~/job-hunter/logs/progress.json` shows nothing running except `hunt`/`posts`. |
| Jobs vanish or lists are empty | A Google credential expired. They click Reconnect in n8n → Credentials. |
| "AI limit reached" | It resumes by itself. More provider keys add headroom. |
| Resume step fails | `curl 127.0.0.1:8765/health`. A cold start takes about 10 s. |
| Webhooks 404 right after a restart | Wait until `/webhook/hunt-list` answers 200. |
| Changing a workflow | 1. Pause auto-pilot (`enabled:false` in `~/job-hunter/logs/autopilot.json`). 2. `docker exec n8n n8n export:workflow --id=<id> --output=/tmp/x.json`, then `docker cp` it out. 3. Patch it with Python. 4. `docker cp` it back, then `docker exec -u root n8n chmod 644 /tmp/x.json`. 5. `import:workflow` and `publish:workflow`. 6. `docker restart n8n`. 7. Wait for `hunt-list`, then turn auto-pilot back on. |
| Skip a company for a while | Add `{"name", "match", "until", "why"}` to `~/job-hunter/logs/skip_companies.json` |
| Teach the post filter | Dismissing posts in the dashboard trains `~/job-hunter/logs/learned_filters.json` |
| Role names | `tidy_role` (Python) and `tidyRole` (JS in the co-pilot) must stay in step |
| Resume file names | `First_Last_Resume - Company - Role.pdf` |
| Resumes in Claude chats | `claude-skills/resume-builder/` is the same template as a Claude skill they can add |

## Before sharing their copy anywhere

Their personal files live only in `~/job-hunter/`, never in this folder. If they want to publish a modified copy, first grep it for their name, email, phone, Sheet and Doc IDs and anything key-like, and only then share it.
