#!/bin/zsh
# ──────────────────────────────────────────────────────────────
#  Start Job Agent: double-click to bring the bot online.
#  Starts Docker Desktop, n8n, the resume renderer and the ngrok
#  tunnel, keeps the Mac awake (while plugged in), then checks
#  that the bot is reachable from the internet.
#  Safe to run again anytime: it skips anything already running.
# ──────────────────────────────────────────────────────────────

# ---- Settings (change these if you rebuild the setup) --------
NGROK_URL="https://YOUR-NGROK-DOMAIN.ngrok-free.dev"   # your free ngrok domain
PUBLIC_URL="https://YOUR-WORKER.workers.dev"        # your Cloudflare Worker address
RENDERER_DIR="$HOME/job-agent-renderer"                              # resume renderer folder
TIMEZONE="Asia/Kolkata"
# ---------------------------------------------------------------

export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.docker/bin:/Applications/Docker.app/Contents/Resources/bin:/Library/Frameworks/Python.framework/Versions/Current/bin:$PATH"
LOG_DIR="$HOME/Library/Logs/JobAgent"; mkdir -p "$LOG_DIR"

ok()   { print -P "   %F{green}✔%f $1"; }
fail() { print -P "   %F{red}✘%f $1"; PROBLEMS=$((PROBLEMS + 1)); }
step() { print -P "\n%B$1%b"; }
PROBLEMS=0
# "light" = only what the Job Agent itself needs (Docker, n8n, resume renderer, dashboard).
# "full"  = also the Telegram tunnel, keep-awake and the watchdog that restarts anything that drops.
MODE="${1:-full}"
if [[ "$MODE" == light ]]; then N=4; else N=6; fi

clear
if [[ "$MODE" == light ]]; then print -P "%B🤖 Opening Job Agent (just what it needs)…%b  $(date '+%d %b, %I:%M %p')"
else print -P "%B🤖 Starting Job Agent with everything…%b  $(date '+%d %b, %I:%M %p')"; fi
rm -f "$HOME/job-hunter/.stopped"      # lets the background watchdog keep everything up again
U=$(id -u)
# Background services run only after you press Start: each is loaded now and then marked "don't load at login",
# so nothing starts by itself when the Mac boots.
svc_up() {
  launchctl enable gui/$U/com.jobagent.$1 2>/dev/null
  launchctl print gui/$U/com.jobagent.$1 >/dev/null 2>&1 || launchctl bootstrap gui/$U "$HOME/Library/LaunchAgents/com.jobagent.$1.plist" 2>/dev/null
  [[ -n "$2" ]] && launchctl kickstart -k gui/$U/com.jobagent.$1 2>/dev/null
  launchctl disable gui/$U/com.jobagent.$1 2>/dev/null
}

# 1) Docker Desktop -------------------------------------------------
step "1/$N  Docker Desktop"
if ! docker info >/dev/null 2>&1; then
  open -g -j -a Docker      # in the background, without its window (-g: don't bring it forward, -j: start hidden)
  print -n "   Waiting for Docker to start"
  for i in {1..90}; do
    docker info >/dev/null 2>&1 && break; print -n "."; sleep 2
    # Docker Desktop sometimes shows its dashboard anyway: close it (Docker keeps running in the menu bar)
    (( i % 3 == 0 )) && osascript -e 'tell application "System Events" to if exists process "Docker Desktop" then set visible of process "Docker Desktop" to false' >/dev/null 2>&1
  done; print
  osascript -e 'tell application "System Events" to if exists process "Docker Desktop" then set visible of process "Docker Desktop" to false' >/dev/null 2>&1
fi
if docker info >/dev/null 2>&1; then
  ok "Docker is running"
else
  fail "Docker didn't start. Open Docker Desktop yourself, wait for the whale icon, then run this again."
  read -k1 "?Press any key to close…"; exit 1
fi

# 2) n8n ------------------------------------------------------------
step "2/$N  n8n (the automation engine)"
if docker ps --format '{{.Names}}' | grep -qx n8n; then
  ok "n8n is already running"
elif docker ps -a --format '{{.Names}}' | grep -qx n8n; then
  docker start n8n >/dev/null && ok "n8n started"
else
  docker run -d --name n8n --restart unless-stopped -p 5678:5678 \
    -e N8N_EDITOR_BASE_URL=http://localhost:5678/ -e N8N_WEBHOOK_URL="$PUBLIC_URL/" -e WEBHOOK_URL="$PUBLIC_URL/" -e N8N_PROXY_HOPS=1 \
    -e GENERIC_TIMEZONE="$TIMEZONE" -e TZ="$TIMEZONE" \
    -e EXECUTIONS_DATA_PRUNE=true -e EXECUTIONS_DATA_MAX_AGE=26 -e EXECUTIONS_DATA_PRUNE_MAX_COUNT=2500 -e DB_SQLITE_VACUUM_ON_STARTUP=true \
    -v n8n_data:/home/node/.n8n docker.n8n.io/n8nio/n8n >/dev/null && ok "n8n created and started"
fi
print -n "   Waiting for n8n to be ready"
for i in {1..60}; do curl -fs http://localhost:5678/healthz >/dev/null && break; print -n "."; sleep 2; done; print
curl -fs http://localhost:5678/healthz >/dev/null && ok "n8n is ready (open http://localhost:5678)" || fail "n8n isn't answering yet. Wait a minute and run this again."

# 3) Resume renderer + dashboard helper -----------------------------
step "3/$N  Resume renderer"
if ! curl -fs -m 5 http://127.0.0.1:8765/health >/dev/null; then
  svc_up renderer restart
  print -n "   Waiting for the renderer"
  # it takes 5-20 s to load its PDF libraries on a cold start: wait for it instead of checking once after 4 s
  for i in {1..30}; do curl -fs -m 3 http://127.0.0.1:8765/health >/dev/null && break; print -n "."; sleep 1; done; print
fi
curl -fs -m 5 http://127.0.0.1:8765/health >/dev/null && ok "Renderer is running" || fail "Renderer didn't start (details: $HOME/job-agent-renderer/renderer.log)"
step "4/$N  Job Agent dashboard + apply helper"
curl -fs -m 8 http://127.0.0.1:8766/health >/dev/null || { svc_up applybot restart; sleep 6; }
curl -fs -m 8 http://127.0.0.1:8766/health >/dev/null && ok "Dashboard is running (http://localhost:8766)" || fail "Dashboard didn't start (details: ~/job-hunter/logs/apply-bot.out)"
if [[ "$MODE" == full ]]; then
svc_up watchdog
launchctl print gui/$U/com.jobagent.watchdog >/dev/null 2>&1 && ok "Watchdog is on (brings anything that drops back within a minute)" || fail "Watchdog isn't loaded"
fi

if [[ "$MODE" == full ]]; then
# 4) ngrok tunnel ---------------------------------------------------
step "5/$N  Secure tunnel (ngrok)"
if pgrep -f "ngrok http" >/dev/null; then
  ok "Tunnel is already running"
else
  svc_up ngrok restart
  sleep 6
  pgrep -f "ngrok http" >/dev/null && ok "Tunnel started" || fail "Tunnel didn't start (details: $LOG_DIR/ngrok.log)"
fi

# 5) Keep awake + online check --------------------------------------
step "6/$N  Online check"
pgrep -f "caffeinate -i -s" >/dev/null || svc_up caffeinate
ok "Mac will stay awake while plugged in (closing the lid still puts it to sleep)"
sleep 2
if curl -fs "$PUBLIC_URL/healthz" >/dev/null; then
  ok "The bot is reachable from the internet"
else
  fail "Not reachable from the internet yet. Wait a minute and run this again."
fi

fi   # end of the full-only steps

# Summary -----------------------------------------------------------
print
if (( PROBLEMS == 0 )) && [[ "$MODE" == light ]]; then
  print -P "%F{green}%B🟢 Job Agent is open.%b%f Telegram, keep-awake and the watchdog were left off."
  print    "   You can close this window."
  open "http://localhost:8766"
elif (( PROBLEMS == 0 )); then
  print -P "%F{green}%B🟢 Job Agent is ONLINE.%b%f Telegram will confirm within ~5 minutes."
  print    "   You can close this window. Everything keeps running in the background."
  open "http://localhost:8766"
else
  print -P "%F{yellow}%B🟠 Job Agent started with $PROBLEMS problem(s).%b%f See the ✘ lines above."
  print    "   Logs are in: $LOG_DIR"
fi
print
read -k1 "?Press any key to close…"
