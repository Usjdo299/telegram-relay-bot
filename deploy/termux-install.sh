#!/data/data/com.termux/files/usr/bin/bash
# Relay bot installer for Termux (Android). No secrets in this file.
# Usage: bash termux-install.sh
set -e
echo "== تجهيز الحزم"
pkg update -y && pkg install -y python curl git termux-api
echo "== تنزيل الكود"
cd ~
rm -rf relay-bot
git clone --depth 1 https://github.com/Usjdo299/telegram-relay-bot relay-bot
cd relay-bot
echo "== تثبيت المكتبات"
pip install -r requirements.txt
if [ ! -f .env ]; then
  echo "!! ملف .env غير موجود. انزله بالرابط المؤقت اللي انرسل لك ثم شغّل: bash deploy/termux-run.sh"
  exit 0
fi
echo "== تشغيل"
bash deploy/termux-run.sh
