#!/data/data/com.termux/files/usr/bin/bash
cd ~/relay-bot
set -a; . ./.env; set +a
termux-wake-lock 2>/dev/null || true
# auto-restart loop: on crash/OOM the bot restores its state from the encrypted Telegram backup
while true; do
  python -m app.main || true
  echo "restart in 5s..."
  sleep 5
done
