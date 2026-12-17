# Job Agent

An AI job-application agent that runs on your own Mac. It finds jobs and recruiter posts, scores each one against your real experience, tailors a one-page PDF resume for it, and applies by email, LinkedIn Easy Apply or Naukri. You approve on Telegram or a local dashboard, or let auto-pilot handle it.

Everything runs locally on free tiers: n8n in Docker, a Python helper, a resume renderer, and a router that spreads AI calls across Groq, NVIDIA and Gemini.

> **Set up with Claude:** open this repo in Claude Code (or attach it to a Claude chat) and say *"set this up for me"*. [`CLAUDE.md`](CLAUDE.md) has the step-by-step instructions Claude follows. If you'd rather do it yourself, follow [`SETUP.md`](SETUP.md).

## What it does

- **Job hunt.** Searches LinkedIn, Naukri, Greenhouse, Lever and Ashby boards plus job-alert emails. Scores every role against your skills inventory and lists the good matches.
- **Recruiter posts.** Reads LinkedIn hiring posts, including screenshots via OCR. It finds every email address in a post, drops job-seeker, freshers-only and off-target posts, and learns from the posts you dismiss.
- **Resume tailoring.** Builds a JD-specific resume using only facts from your master resume and skills inventory, checks it for invented claims, and gives it an ATS-style coverage score.
- **Applying.**
  - Email applications are scheduled for working hours, with duplicate guards and a check that the attachment's file name matches the role.
  - Naukri 1-click applications run in a background browser and answer the recruiter's screening questions.
  - LinkedIn Easy Apply forms are filled, but the helper never presses Submit on its own.
- **Telegram bot.** Approve or reject jobs, ask for a resume for any JD, and get daily summaries.
- **Dashboard** at `http://127.0.0.1:8766`. It has New, Drafts, Scheduled, Applied, Failed, Starred and Dismissed views, plus category and remote filters, auto-pilot controls and AI usage.

## Architecture

```
Telegram ─► (Cloudflare Worker, optional) ─► ngrok ─► n8n (Docker, :5678)
                                                     │  ├─ "Job Hunter (search + apply)"      n8n/job_hunter.json
                                                     │  └─ "Job Application Co-pilot"         n8n/copilot.json
                                                     │        Google Sheets / Docs / Drive / Gmail
                                                     ▼
                         apply helper (Python, :8766)  apply-bot/apply_bot.py
                           ├─ dashboard.html, auto-pilot, recruiter-post search, Naukri/LinkedIn browser (Playwright)
                           ├─ AI router /v1/chat/completions → Groq → NVIDIA → Gemini   apply-bot/ai_router.py
                           └─ SQLite state  ~/job-hunter/data/jobagent.db
                         resume renderer (Python, :8765)  renderer/render_server.py → generate_resume.py (ReportLab)
                         LaunchAgents keep it all running   launchd/*.plist
                         "Job Agent" Mac app: start / stop / status   app/
```

## Repo layout

| Path | What it is |
|---|---|
| `apply-bot/` | Local helper: API, dashboard, auto-pilot, browser automation, AI router |
| `renderer/` | PDF resume engine and its HTTP server |
| `n8n/` | The two n8n workflows (credentials unlinked, IDs replaced with placeholders) |
| `config/` | AI provider routes, key-file template, filter templates |
| `launchd/` | LaunchAgents (`__HOME__` is replaced by `scripts/install.sh`) |
| `app/` | The "Job Agent" Mac app's scripts and AppleScript |
| `claude-skills/resume-builder/` | A Claude skill for the same resume template, for building resumes in Claude chats |
| `templates/` | Skills-inventory doc template and Google Sheet tab layout |
| `cloudflare/` | Optional Worker giving Telegram a stable URL |
| `scripts/` | Installer, watchdog, Telegram test helper |

## Privacy

No personal data or secrets are in this repo. The sample persona "Alex Sample" stands in for the real person, and every ID and key is a placeholder. Your own `config.json`, `profile.json`, `.ai_keys.json`, database, logs and resumes stay on your Mac, and `.gitignore` keeps them out of git.

## Honesty rules built in

The agent claims only what your skills inventory lists under **CONFIRMED** and never anything under **GAPS - NEVER CLAIM**. A claim checker rejects drafts that inflate tool use or seniority. It never presses a final Submit on job sites without you.
