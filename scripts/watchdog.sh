#!/bin/zsh
# Job Agent watchdog: runs every minute (LaunchAgent com.jobagent.watchdog) and quietly brings back anything that went down.
# It does nothing while you've chosen "Stop Job Agent" (that creates ~/job-hunter/.stopped).
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.docker/bin:/Applications/Docker.app/Contents/Resources/bin:/Library/Frameworks/Python.framework/Versions/Current/bin:$PATH"
LOG="$HOME/job-hunter/logs/watchdog.log"; mkdir -p "$(dirname "$LOG")"
say() { print "$(date '+%Y-%m-%d %H:%M:%S') $1" >> "$LOG"; }
[[ -f "$HOME/job-hunter/.stopped" ]] && exit 0
U=$(id -u)
NGROK_URL="https://YOUR-NGROK-DOMAIN.ngrok-free.dev"

# 1) apply helper + dashboard (port 8766): restart if it doesn't answer twice in a row
if ! curl -fs -m 8 http://127.0.0.1:8766/health >/dev/null; then
  sleep 5
  if ! curl -fs -m 8 http://127.0.0.1:8766/health >/dev/null; then
    launchctl kickstart -k gui/$U/com.jobagent.applybot && say "helper was not answering: restarted"
  fi
fi
# 2) resume renderer (port 8765)
if ! curl -fs -m 8 http://127.0.0.1:8765/health >/dev/null; then
  launchctl kickstart -k gui/$U/com.jobagent.renderer && say "renderer was down: restarted"
fi
# 3) Docker Desktop and n8n
if ! docker info >/dev/null 2>&1; then
  # Docker is never reopened here: if you quit it, it stays closed until you press Start in Job Agent.
  if ! pgrep -xq "Docker Desktop" && ! pgrep -q -f "Docker.app/Contents/MacOS"; then [[ -f /tmp/jobagent.dockerdown ]] || { touch /tmp/jobagent.dockerdown; say "Docker is closed: left closed (press Start in Job Agent to bring it back)"; }; fi
else
  rm -f /tmp/jobagent.dockerdown
  if ! docker ps --format '{{.Names}}' | grep -qx n8n; then docker start n8n >/dev/null 2>&1 && say "n8n was stopped: started"
  elif ! curl -fs -m 8 http://localhost:5678/healthz >/dev/null; then
    sleep 10; curl -fs -m 8 http://localhost:5678/healthz >/dev/null || { docker restart n8n >/dev/null 2>&1 && say "n8n was not answering: restarted"; }
  fi
fi
# 4) ngrok tunnel (Telegram reaches the bot through it) and keep-awake run as their own LaunchAgents (KeepAlive)
for L in ngrok caffeinate; do
  launchctl print gui/$U/com.jobagent.$L >/dev/null 2>&1 || { launchctl enable gui/$U/com.jobagent.$L; launchctl bootstrap gui/$U "$HOME/Library/LaunchAgents/com.jobagent.$L.plist" 2>/dev/null && say "$L agent was not loaded: loaded"; launchctl disable gui/$U/com.jobagent.$L; }
done
if ! pgrep -f "ngrok http" >/dev/null; then launchctl kickstart -k gui/$U/com.jobagent.ngrok && say "tunnel was down: restarted"; fi
# keep the log small
[[ -f "$LOG" ]] && (( $(wc -l < "$LOG") > 2000 )) && tail -500 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
exit 0
