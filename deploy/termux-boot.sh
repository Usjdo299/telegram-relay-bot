# يوضع في ~/.termux/boot/start-relay.sh حتى يشتغل البوت تلقائياً بعد إعادة تشغيل الهاتف
#!/data/data/com.termux/files/usr/bin/sh
nohup bash ~/relay-bot/deploy/termux-run.sh > ~/relay-bot/boot.log 2>&1 &
