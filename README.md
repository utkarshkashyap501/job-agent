# Job Agent

An AI job-application agent that runs on your own Mac. It finds jobs and recruiter posts, scores each one against your real experience, tailors a one-page PDF resume for it, and applies by email, Naukri 1-click or LinkedIn Easy Apply. You approve things on Telegram or on a local dashboard, or let auto-pilot handle it.

Everything runs locally on free tiers: n8n in Docker, a Python helper, a resume renderer, and an AI router that spreads calls across Groq, NVIDIA and Gemini.

## Get started

1. Click **Code → Download ZIP** above and unzip it.
2. Open the unzipped folder with Claude: [Claude Code](https://claude.com/claude-code), or a Claude chat connected to the folder.
3. Say **"set this up for me"**.

Claude follows [`CLAUDE.md`](CLAUDE.md) and does the setup end to end. Your part is the things that need your own hands:

- answering questions about your experience
- signing in to Google, ngrok and the job sites
- creating a Telegram bot
- pasting your own API keys

Plan for about an hour.

**You'll need:**
- a Mac (Apple Silicon or Intel)
- a Google account and a Telegram account
- a free [Groq](https://console.groq.com) API key
- optionally, free [NVIDIA](https://build.nvidia.com) and [Google AI Studio](https://aistudio.google.com) keys as backups

## What it does

- **Finds jobs.** It searches LinkedIn, Naukri, Greenhouse, Lever and Ashby boards plus your job-alert emails. It scores every role against your skills and lists only the good matches.
- **Reads recruiter posts.** It reads LinkedIn hiring posts, including screenshots through OCR, and picks up every email address in a post. It skips job-seeker, freshers-only and off-target posts, and learns from the posts you dismiss.
- **Tailors your resume.** It builds a resume for each job description using only facts from your master resume and skills library. It rejects inflated claims and gives an ATS-style coverage score.
- **Applies for you.** Email applications are scheduled for working hours, with duplicate and attachment-name checks. Naukri 1-click runs in a background browser and answers the screening questions. LinkedIn Easy Apply forms are filled in, but it never presses the final Submit on its own.
- **Telegram bot.** Paste a job description to get a fit score and a tailored PDF. You can also approve applications and add new skills from Telegram.
- **Dashboard** at `http://127.0.0.1:8766`. It has New, Drafts, Scheduled, Applied, Failed and Dismissed views, plus role-category and remote filters, auto-pilot controls and AI usage.

## How it fits together

```
Telegram ─► ngrok ─► n8n (Docker :5678)
                     ├─ Job Hunter workflow      search, scoring, webhooks
                     └─ Co-pilot workflow        bot, resume tailoring, Gmail / Sheets / Docs
                          │
                          ▼
            Apply helper (:8766)   dashboard, auto-pilot, browser automation, AI router
            Resume renderer (:8765) one-page PDF template
            LaunchAgents + "Job Agent" Mac app keep it running
```

| Folder | Contents |
|---|---|
| `apply-bot/` | Local helper, dashboard, AI router |
| `renderer/` | PDF resume engine |
| `n8n/` | The two n8n workflows |
| `scripts/` | Installer and `personalize.py` (puts your details in place of the sample person) |
| `templates/` | Skills library template, ready-made Google Sheet, details form |
| `launchd/`, `app/` | Background services and the Mac app |
| `claude-skills/resume-builder/` | The same resume template as a Claude skill |
| `config/` | AI provider routes and filter templates |

## Honest by design

- The agent claims only what your skills library lists as **CONFIRMED** and never anything under **GAPS - NEVER CLAIM**.
- A checker rejects drafts that overstate how you used a tool or the seniority you held.
- Nothing is submitted on a job site, and no email is sent, unless you approve it or have switched on auto-pilot yourself.

## Privacy

The repo ships with a sample person, "Alex Sample", and contains no real personal data or keys. Your details, keys, database, logs and resumes stay in `~/job-hunter/` on your Mac and never go into this folder.

## Disclaimer

Use it responsibly and within each job site's terms. You're responsible for every application sent in your name.
