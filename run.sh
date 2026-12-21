#!/data/data/com.termux/files/usr/bin/bash
# Auto strážca – beh každých 15 minút v Termuxe
cd "$HOME/auto-strazca" || exit 1
[ -f "$HOME/.auto_env" ] && source "$HOME/.auto_env"
termux-wake-lock 2>/dev/null

while true; do
    # log nech nerastie donekonečna
    if [ -f log.txt ] && [ "$(wc -c < log.txt)" -gt 2000000 ]; then
        tail -c 500000 log.txt > log.tmp && mv log.tmp log.txt
    fi
    timeout 840 python auto_strazca.py >> log.txt 2>&1
    sleep 900
done
