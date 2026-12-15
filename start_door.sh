#!/bin/bash
# Door system control (systemd: door.service + door-relay.service)
#   bash start_door.sh          start / restart door script
#   bash start_door.sh stop     stop door script
#   bash start_door.sh stopall  stop door script and stream relay
#   bash start_door.sh status   show status
#   bash start_door.sh log      live log (Ctrl+C to exit)
st() { systemctl is-active "$1" 2>/dev/null; }

case "$1" in
    stop)
        sudo systemctl stop door.service && echo "[OK] Door script stopped (door locked)" ;;
    stopall)
        sudo systemctl stop door.service door-relay.service && echo "[OK] Door script and stream relay stopped" ;;
    status)
        echo "Stream relay : $(st door-relay.service)   (auto-start: $(systemctl is-enabled door-relay.service 2>/dev/null))"
        echo "Door script  : $(st door.service)   (auto-start: $(systemctl is-enabled door.service 2>/dev/null))"
        echo "Relay GPIO18 : $(pigs r 18 2>/dev/null) (0 = locked)" ;;
    log)
        tail -n 30 -f ~/facial_recognition/face.log ;;
    *)
        sudo systemctl start door-relay.service
        sudo systemctl restart door.service
        echo "[OK] Stream relay: $(st door-relay.service)"
        echo "[OK] Door script restarted. Wait ~40 s for models to load (log: face.log)." ;;
esac
