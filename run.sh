#!/data/data/com.termux/files/usr/bin/bash
# Auto strážca – beh každých 15 minút v Termuxe
cd "$HOME/auto-strazca" || exit 1
[ -f "$HOME/.auto_env" ] && source "$HOME/.auto_env"

# ak už jedna slučka beží, druhú nespúšťaj
if [ -f run.pid ] && kill -0 "$(cat run.pid)" 2>/dev/null; then
    echo "Auto strážca už beží (PID $(cat run.pid))"
    exit 0
fi
echo $$ > run.pid
termux-wake-lock 2>/dev/null

while true; do
    # log nech nerastie donekonečna
    if [ -f log.txt ] && [ "$(wc -c < log.txt)" -gt 2000000 ]; then
        tail -c 500000 log.txt > log.tmp && mv log.tmp log.txt
    fi
    timeout 1500 python auto_strazca.py >> log.txt 2>&1
    sleep 900
done
