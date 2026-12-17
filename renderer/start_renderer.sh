#!/bin/zsh
# Starts the resume renderer in the background (log: ~/job-agent-renderer/renderer.log)
cd "$(dirname "$0")"
pkill -f render_server.py 2>/dev/null
nohup python3 render_server.py > renderer.log 2>&1 &
sleep 1; curl -s http://127.0.0.1:8765/health && echo "  <- renderer running"
