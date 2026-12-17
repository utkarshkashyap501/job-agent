#!/bin/zsh
# Sends a message (or a button tap) to your Job Agent bot from this Mac, as if you did it in Telegram.
#   ./send_to_bot.sh "https://job-link"      a message
#   ./send_to_bot.sh "/hunt"                 a command
#   ./send_to_bot.sh "cb:hunt:a:<jobId>"     a button tap (e.g. 🚀 Apply on a card)
TEXT="$1"
SECRET="CHANGE_ME_TELEGRAM_SECRET"
BODY=$(python3 - "$TEXT" <<'PY'
import json, sys, time
t, now = sys.argv[1], int(time.time())
me = {"id": 123456789, "is_bot": False, "first_name": "Alex"}
chat = {"id": 123456789, "type": "private"}
if t.startswith("cb:"):
    u = {"update_id": now, "callback_query": {"id": str(now), "from": me, "data": t[3:],
         "message": {"message_id": 1, "date": now, "chat": chat, "text": ""}}}
else:
    u = {"update_id": now, "message": {"message_id": now % 1000000, "date": now, "chat": chat, "from": me, "text": t}}
print(json.dumps(u))
PY
)
curl -s -o /dev/null -w "%{http_code}" -X POST "http://localhost:5678/webhook/00000000-0000-4000-8000-000000000001/webhook" \
  -H "Content-Type: application/json" -H "X-Telegram-Bot-Api-Secret-Token: $SECRET" -d "$BODY" && echo " → sent to the bot"
