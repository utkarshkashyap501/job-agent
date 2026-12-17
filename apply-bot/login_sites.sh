#!/bin/zsh
# One-time: opens the Job Agent Chrome window on the LinkedIn and Naukri sign-in pages.
# Sign in there (tick "keep me signed in"), then just leave or close the window. Sessions are remembered.
K=$(python3 -c "import json;print(json.load(open('$(dirname "$0")/config.json'))['hunt_key'])")
curl -fs -X POST http://127.0.0.1:8766/login -H "x-hunt-key: $K" -H 'Content-Length: 0' >/dev/null \
  && echo "Opened the Job Agent Chrome window. Sign in to LinkedIn and Naukri there." \
  || echo "The apply helper isn't running. Start it with ./start_apply_bot.sh first."
