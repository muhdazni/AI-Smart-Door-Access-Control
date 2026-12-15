# Live door log without FPS lines. Ctrl+C to exit.
L=~/facial_recognition/face.log
echo "=== DOOR LOG $(date +%T) | Ctrl+C to exit ==="
echo "Door script: $(systemctl is-active door.service) | Relay: $([ "$(pigs r 18)" = 1 ] && echo OPEN || echo locked) | Keypad: $(ls /dev/input/by-id/ 2>/dev/null | grep -c event-kbd) connected"
grep -a -e '\[INFO\]' -e '\[WARN\]' -e '\[ERROR\]' $L | tail -4
echo "--- waiting for keypad / unlock ---"
tail -n 0 -f $L | grep -a --line-buffered -v 'Display FPS'
