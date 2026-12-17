#!/bin/zsh
# Job Agent Status: a quick look at what's running. Changes nothing.
PUBLIC_URL="https://YOUR-WORKER.workers.dev"
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.docker/bin:/Applications/Docker.app/Contents/Resources/bin:$PATH"
row() { if eval "$2" >/dev/null 2>&1; then print -P "   %F{green}●%f $1"; else print -P "   %F{red}●%f $1"; DOWN=$((DOWN + 1)); fi; }
DOWN=0
clear
print -P "%B📊 Job Agent status%b  $(date '+%d %b, %I:%M %p')\n"
row "Docker Desktop"             "docker info"
row "n8n (localhost:5678)"       "curl -fs http://localhost:5678/healthz"
row "Resume renderer"            "curl -fs -m 8 http://127.0.0.1:8765/health"
row "Dashboard + apply helper"   "curl -fs -m 8 http://127.0.0.1:8766/health"
row "Watchdog (auto-restart)"    "launchctl print gui/$(id -u)/com.jobagent.watchdog"
row "ngrok tunnel"               "pgrep -f 'ngrok http'"
row "Keep-awake"                 "pgrep -f 'caffeinate -i -s'"
row "Reachable from internet"    "curl -fs $PUBLIC_URL/healthz"
print
(( DOWN == 0 )) && print -P "%F{green}%B🟢 Everything is running.%b%f" || print -P "%F{yellow}%B🟠 $DOWN item(s) down.%b%f Open the Job Agent app and choose Start / fix everything."
[[ -f "$HOME/job-hunter/.stopped" ]] && print -P "   %F{yellow}You stopped Job Agent earlier, so nothing restarts by itself until you choose Start.%f"
print
read -k1 "?Press any key to close…"
