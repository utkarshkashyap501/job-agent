# Setup guide

Tested on macOS (Apple Silicon). Plan for about an hour. You need:

- a Google account
- a Telegram account
- free API keys from [Groq](https://console.groq.com) (required), plus [NVIDIA](https://build.nvidia.com) and [Google AI Studio](https://aistudio.google.com) (optional backups)

## 1. Install the prerequisites

```bash
brew install --cask docker        # Docker Desktop
brew install ngrok python@3.12
```

Open Docker Desktop once and let it finish starting. To keep its window from popping up, turn off **Settings → General → Open Docker Dashboard when Docker Desktop starts**.

## 2. Copy the files into place

```bash
git clone https://github.com/<you>/job-agent && cd job-agent
./scripts/install.sh
```

This creates the following:

- `~/job-hunter/`: the helper, logs, resumes and AI config
- `~/job-agent-renderer/`: the resume renderer
- `~/Library/LaunchAgents/com.jobagent.*.plist`

It also sets up the Python venv with Playwright.

## 3. Fill in your details

| File | What to change |
|---|---|
| `~/job-hunter/apply-bot/profile.json` | Your name, contact details, current company and title, education, notice period, expected pay, addresses, years per skill. Used to answer application forms. |
| `~/job-hunter/apply-bot/config.json` | Set `hunt_key` to a long random string, e.g. from `openssl rand -hex 16`. Use the same value in n8n (step 6). |
| `~/job-hunter/.ai_keys.json` | Your `nvidia` and `gemini` keys (Groq's key goes in n8n). Keep it `chmod 600`. |
| `~/job-hunter/logs/skip_companies.json` | Optional: companies to skip until a date, e.g. a cool-down after applying. |

## 4. Start n8n

```bash
docker run -d --name n8n --restart unless-stopped -p 5678:5678 \
  -e GENERIC_TIMEZONE="Asia/Kolkata" -e TZ="Asia/Kolkata" \
  -e N8N_DEFAULT_BINARY_DATA_MODE=filesystem \
  -e WEBHOOK_URL="https://YOUR-NGROK-DOMAIN.ngrok-free.dev/" \
  --add-host host.docker.internal:host-gateway \
  -v n8n_data:/home/node/.n8n docker.n8n.io/n8nio/n8n
```

Open http://localhost:5678 and create the owner account.

## 5. Google: one Sheet, one Doc, OAuth

1. Create a Google Sheet with the tabs and headers in [`templates/google_sheet_tabs.md`](templates/google_sheet_tabs.md). Copy its ID from the URL.
2. Create a Google Doc from [`templates/skills_inventory_template.md`](templates/skills_inventory_template.md). This is the **skills library**: every true skill goes under CONFIRMED, everything you must never claim goes under GAPS. Copy its ID.
3. In Google Cloud Console:
   1. Create a project and enable the Gmail, Sheets, Docs and Drive APIs.
   2. Create an OAuth client of type "Web application" with redirect URI `http://localhost:5678/rest/oauth2-credential/callback`.
   3. Add yourself as a test user.
4. In n8n → Credentials, create **Gmail account**, **Google Sheets account**, **Google Docs account** and **Google Drive account** with that client.

   > In "Testing" mode Google expires these tokens about every 7 days. When n8n says a credential "needs to be reconnected", open it and click **Reconnect**. Publishing the OAuth app removes the 7-day limit.

## 6. Telegram and Groq credentials

1. In Telegram, talk to **@BotFather** → `/newbot`, and keep the token.
2. Message **@userinfobot** to get your numeric chat id.
3. In n8n, create a **Telegram account** credential (the bot token) and a **Groq account** credential (your Groq key).

## 7. Import the workflows

```bash
docker cp n8n/job_hunter.json n8n:/tmp/ && docker cp n8n/copilot.json n8n:/tmp/
docker exec -u root n8n chmod 644 /tmp/job_hunter.json /tmp/copilot.json
docker exec n8n n8n import:workflow --input=/tmp/job_hunter.json
docker exec n8n n8n import:workflow --input=/tmp/copilot.json
```

Then, in both workflows in the n8n editor, replace these placeholders (search the nodes):

| Placeholder | Replace with |
|---|---|
| `YOUR_GOOGLE_SHEET_ID` | your Sheet ID |
| `YOUR_SKILLS_DOC_ID` | your skills Doc ID |
| `CHANGE_ME_HUNT_KEY` | the `hunt_key` from `config.json` |
| `CHANGE_ME_TELEGRAM_SECRET` | a random string (Telegram webhook secret) |
| `123456789` | your Telegram chat id |
| `Alex Sample` / sample facts | your details |

- **Master resume.** The co-pilot's **Master resume** node is the only source of locked resume facts. Rewrite its `M` object with your real experience, bullets, certifications and education, and keep the shape.
- **Sample text in other nodes.** Also update the sample persona text in **Draft note request**, **Pick note**, **Skill engine** and **Owner assistant**.
- **Credentials.** Open each red node and pick your credential.
- **Publish.** Publish and activate both workflows.

## 8. Tunnel for Telegram

```bash
ngrok config add-authtoken <token>
```

Claim your free static domain in the ngrok dashboard, then put it in:

- `launchd/com.jobagent.ngrok.plist` (copied to `~/Library/LaunchAgents`)
- `app/start.sh`
- n8n's `WEBHOOK_URL`

Optional: deploy [`cloudflare/worker.example.js`](cloudflare/worker.example.js) for a stable public URL and set `PUBLIC_URL` in `app/start.sh` and `app/status.sh`.

## 9. Start everything

```bash
for a in renderer applybot ngrok caffeinate watchdog; do
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jobagent.$a.plist
done
curl -s http://127.0.0.1:8765/health; curl -s http://127.0.0.1:8766/health
```

Open the dashboard at http://127.0.0.1:8766. Run `~/job-hunter/apply-bot/login_sites.sh` once to sign in to LinkedIn and Naukri in the helper's browser profile.

### Optional: the Mac app

```bash
mkdir -p build && osacompile -o "build/Job Agent.app" app/main.applescript
cp app/*.sh README.md SETUP.md "build/Job Agent.app/Contents/Resources/"
mv "build/Job Agent.app" /Applications/
codesign --force --deep -s - "/Applications/Job Agent.app"
```

## 10. Test

1. Send `/start` to your bot.
2. Paste a job description; you should get a fit score and a tailored PDF.
3. In the dashboard, run a search, then check that resumes land in `~/job-hunter/resumes/`.

Turn on auto-pilot only after a few manual runs look right.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Jobs vanish or lists are empty | A Google credential expired. Reconnect it in n8n → Credentials. |
| "AI limit reached" | It resumes by itself. Add NVIDIA or Gemini keys for more headroom. |
| Resume step fails | `curl 127.0.0.1:8765/health`. The renderer takes about 10 s on a cold start. |
| Helper not answering | `launchctl kickstart -k gui/$(id -u)/com.jobagent.applybot`, then see `~/job-hunter/logs/apply-bot.log`. |
| n8n webhooks 404 right after a restart | Wait until `/webhook/hunt-list` answers 200. |
