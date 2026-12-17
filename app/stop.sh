#!/bin/zsh
# ──────────────────────────────────────────────────────────────
#  Stop Job Agent: double-click to take the bot offline cleanly.
#  While it's stopped, the Cloudflare Worker politely tells anyone
#  who messages the bot that it's offline, and alerts you on Telegram.
# ──────────────────────────────────────────────────────────────
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.docker/bin:/Applications/Docker.app/Contents/Resources/bin:$PATH"
ok() { print -P "   %F{green}✔%f $1"; }

clear
print -P "%B🛑 Stopping Job Agent…%b  $(date '+%d %b, %I:%M %p')\n"
touch "$HOME/job-hunter/.stopped" && ok "Watchdog paused (it won't restart anything until you choose Start)"

U=$(id -u)
launchctl bootout gui/$U/com.jobagent.ngrok 2>/dev/null; pkill -f "ngrok http"; ok "Tunnel (ngrok) stopped"
launchctl bootout gui/$U/com.jobagent.caffeinate 2>/dev/null; pkill -f "caffeinate -i -s"; ok "Keep-awake turned off"
for L in watchdog applybot renderer; do launchctl bootout gui/$U/com.jobagent.$L 2>/dev/null; done; ok "Dashboard, renderer and watchdog stopped"
for L in watchdog applybot renderer ngrok caffeinate; do launchctl disable gui/$U/com.jobagent.$L 2>/dev/null; done; ok "Nothing will start by itself at login"
if docker info >/dev/null 2>&1; then
  docker stop n8n >/dev/null 2>&1 && ok "n8n stopped (your workflows and data are kept)" || ok "n8n wasn't running"
  print
  if read -q "?   Also quit Docker Desktop to save battery? (y/N) "; then
    print; osascript -e 'quit app "Docker Desktop"' >/dev/null 2>&1 || osascript -e 'quit app "Docker"' >/dev/null 2>&1
    ok "Docker Desktop is quitting"
  else
    print; ok "Docker Desktop left open"
  fi
else
  ok "Docker isn't running"
fi

print -P "\n%F{red}%B🔴 Job Agent is OFFLINE.%b%f Anyone who messages the bot gets a polite offline notice,"
print    "   and you'll get a Telegram alert within ~10 minutes. Open the Job Agent app and choose Start to go back online."
print
read -k1 "?Press any key to close…"
