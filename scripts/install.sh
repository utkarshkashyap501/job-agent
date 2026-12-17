#!/bin/zsh
# Copies this repo into the folders the Job Agent runs from and installs the LaunchAgents.
# Safe to re-run: it never overwrites your personal config.json, profile.json or AI keys.
set -e
REPO="$(cd "$(dirname "$0")/.." && pwd)"
JH="$HOME/job-hunter"; RD="$HOME/job-agent-renderer"; LA="$HOME/Library/LaunchAgents"
mkdir -p "$JH/apply-bot" "$JH/logs" "$JH/resumes" "$RD" "$LA" "$HOME/Library/Logs/JobAgent"

cp "$REPO"/apply-bot/{apply_bot.py,ai_router.py,collect.js,aiusage.js,dashboard.html,start_apply_bot.sh,login_sites.sh,set_workday_password.sh} "$JH/apply-bot/"
[[ -f "$JH/apply-bot/config.json"  ]] || cp "$REPO/apply-bot/config.example.json"  "$JH/apply-bot/config.json"
[[ -f "$JH/apply-bot/profile.json" ]] || cp "$REPO/apply-bot/profile.example.json" "$JH/apply-bot/profile.json"
cp "$REPO/config/ai_providers.json" "$JH/"
[[ -f "$JH/.ai_keys.json" ]] || { cp "$REPO/config/ai_keys.example.json" "$JH/.ai_keys.json"; chmod 600 "$JH/.ai_keys.json"; }
[[ -f "$JH/logs/learned_filters.json" ]] || cp "$REPO/config/learned_filters.example.json" "$JH/logs/learned_filters.json"
[[ -f "$JH/logs/skip_companies.json"  ]] || echo "[]" > "$JH/logs/skip_companies.json"
cp "$REPO"/scripts/{watchdog.sh,send_to_bot.sh} "$JH/"
cp "$REPO"/renderer/{render_server.py,generate_resume.py,start_renderer.sh} "$RD/"
chmod +x "$JH"/*.sh "$JH"/apply-bot/*.sh "$RD"/*.sh

PY3="$(command -v python3)"
for p in "$REPO"/launchd/*.plist; do
  sed -e "s#__HOME__#$HOME#g" -e "s#/Library/Frameworks/Python.framework/Versions/3.14/bin/python3#$PY3#g" "$p" > "$LA/$(basename "$p")"
done

if [[ ! -d "$JH/apply-bot/.venv" ]]; then
  python3 -m venv "$JH/apply-bot/.venv"
  "$JH/apply-bot/.venv/bin/pip" install -q playwright pypdf pyobjc-framework-Vision pyobjc-framework-Quartz
  "$JH/apply-bot/.venv/bin/python" -m playwright install chromium
fi
python3 -m pip install -q --user reportlab 2>/dev/null || python3 -m pip install -q --break-system-packages reportlab
echo "Installed. Next: edit $JH/apply-bot/config.json, $JH/apply-bot/profile.json and $JH/.ai_keys.json, then follow SETUP.md from step 5."
