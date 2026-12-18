#!/bin/zsh
# ──────────────────────────────────────────────────────────────
#  Stop Job Agent: turns everything off cleanly.
#  Your workflows, jobs and settings are kept.
# ──────────────────────────────────────────────────────────────
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.docker/bin:/Applications/Docker.app/Contents/Resources/bin:$PATH"
ok() { print -P "   %F{green}✔%f $1"; }

clear
print -P "%B🛑 Stopping Job Agent…%b  $(date '+%d %b, %I:%M %p')\n"
touch "$HOME/job-hunter/.stopped" && ok "Watchdog paused (it won't restart anything until you choose Start)"

U=$(id -u)
launchctl bootout gui/$U/com.jobagent.caffeinate 2>/dev/null; pkill -f "caffeinate -i -s"; ok "Keep-awake turned off"
for L in watchdog applybot renderer; do launchctl bootout gui/$U/com.jobagent.$L 2>/dev/null; done; ok "Dashboard, renderer and watchdog stopped"
for L in watchdog applybot renderer caffeinate; do launchctl disable gui/$U/com.jobagent.$L 2>/dev/null; done; ok "Nothing will start by itself at login"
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

print -P "\n%F{red}%B🔴 Job Agent is stopped.%b%f Open the Job Agent app and choose Start to turn it back on."
print
read -k1 "?Press any key to close…"
