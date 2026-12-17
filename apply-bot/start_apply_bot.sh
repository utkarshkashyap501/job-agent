#!/bin/zsh
# Starts (or restarts) the Job Agent apply helper in the background.
PLIST="$HOME/Library/LaunchAgents/com.jobagent.applybot.plist"
if [[ -f "$PLIST" ]]; then
  launchctl bootout gui/$(id -u) "$PLIST" 2>/dev/null
  launchctl bootstrap gui/$(id -u) "$PLIST" && echo "Apply helper started (it also starts by itself when you log in)."
else
  cd "$(dirname "$0")" && nohup .venv/bin/python apply_bot.py >> "$HOME/job-hunter/logs/apply-bot.out" 2>&1 &
  echo "Apply helper started."
fi
sleep 2; curl -fs http://127.0.0.1:8766/health && echo " ✔ healthy"
