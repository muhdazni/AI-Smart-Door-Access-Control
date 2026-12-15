"""
Stream relay for the door camera.

door_system.py writes the latest frame to /dev/shm/door_cam.jpg and this
separate process serves it to Home Assistant. When the door script restarts,
the stream keeps sending the last frame with an OFFLINE label so the HA
camera card doesn't freeze.

Run: ~/face-env/bin/python3 -u stream_relay.py
"""
import os
import re
import time
import logging

import cv2
import numpy as np
from flask import Flask, Response, abort, send_file

FRAME_FILE = "/dev/shm/door_cam.jpg"
CLIP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "clips")
CLIP_NAME_RE = re.compile(r"^\d{8}_\d{6}_[a-z_]+\.mp4$")   # only allow clip file names
PORT = 8080
MAX_FPS = 20
STALE_AFTER = 3.0      # seconds without a new frame = door script offline
KEEPALIVE_EVERY = 1.0

logging.getLogger("werkzeug").setLevel(logging.ERROR)
app = Flask(__name__)

_cache = {"mtime": 0.0, "jpg": None}
_offline_cache = {"src_mtime": -1.0, "jpg": None}


def placeholder_jpg(text="Waiting for camera..."):
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    cv2.putText(img, text, (60, 240), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)
    return cv2.imencode(".jpg", img)[1].tobytes()


def read_frame():
    """Returns (jpg bytes, mtime) or (None, 0)."""
    try:
        mtime = os.stat(FRAME_FILE).st_mtime
    except FileNotFoundError:
        return None, 0.0
    if mtime != _cache["mtime"]:
        try:
            with open(FRAME_FILE, "rb") as f:
                data = f.read()
            if len(data) > 100:          # skip half-written file
                _cache["jpg"], _cache["mtime"] = data, mtime
        except OSError:
            pass
    return _cache["jpg"], _cache["mtime"]


def offline_jpg(jpg, mtime):
    """Last frame, darkened, with an OFFLINE label."""
    if _offline_cache["src_mtime"] != mtime or _offline_cache["jpg"] is None:
        img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR) if jpg else None
        if img is None:
            _offline_cache["jpg"] = placeholder_jpg("Camera OFFLINE")
        else:
            img = (img * 0.45).astype(np.uint8)
            cv2.putText(img, "OFFLINE - door script restarting", (20, 40),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2)
            cv2.putText(img, "Will reconnect automatically", (20, 75),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
            _offline_cache["jpg"] = cv2.imencode(".jpg", img)[1].tobytes()
        _offline_cache["src_mtime"] = mtime
    return _offline_cache["jpg"]


def part(jpg):
    return (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
            + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")


def generate():
    last_sent_mtime = None
    last_sent_time = 0.0
    min_gap = 1.0 / MAX_FPS
    while True:
        jpg, mtime = read_frame()
        now = time.time()
        live = jpg is not None and (now - mtime) < STALE_AFTER
        if live:
            if mtime != last_sent_mtime and now - last_sent_time >= min_gap:
                yield part(jpg)
                last_sent_mtime, last_sent_time = mtime, now
                continue
        elif now - last_sent_time >= KEEPALIVE_EVERY:
            yield part(offline_jpg(jpg, mtime) if jpg else placeholder_jpg())
            last_sent_mtime, last_sent_time = None, now
            continue
        time.sleep(0.02)


@app.route("/video")
def video():
    return Response(generate(), mimetype="multipart/x-mixed-replace; boundary=frame")


@app.route("/snapshot")
def snapshot():
    jpg, mtime = read_frame()
    if jpg is None:
        return Response(placeholder_jpg(), mimetype="image/jpeg")
    if time.time() - mtime >= STALE_AFTER:
        return Response(offline_jpg(jpg, mtime), mimetype="image/jpeg")
    return Response(jpg, mimetype="image/jpeg")


@app.route("/clips/<name>")
def clip(name):
    """Event video clips (downloaded by HA)."""
    if not CLIP_NAME_RE.match(name):
        abort(404)
    path = os.path.join(CLIP_DIR, name)
    if not os.path.isfile(path):
        abort(404)
    return send_file(path, mimetype="video/mp4")


@app.route("/")
def index():
    return '<html><body style="margin:0;background:#000"><img src="/video" width="100%"></body></html>'


if __name__ == "__main__":
    print(f"[RELAY] Stream relay ready: http://0.0.0.0:{PORT}/video (reading {FRAME_FILE})", flush=True)
    app.run(host="0.0.0.0", port=PORT, threaded=True, use_reloader=False)
