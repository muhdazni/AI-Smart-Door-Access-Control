from picamera2 import Picamera2
import face_recognition
import cv2
import pickle
import threading
import time
import numpy as np
from gpiozero import Button, DigitalOutputDevice
import glob, struct, select, fcntl
from gpiozero.pins.pigpio import PiGPIOFactory
from flask import Flask, Response
from PIL import ImageFont
from luma.core.interface.serial import i2c
from luma.core.render import canvas
from luma.oled.device import ssd1306
import logging
import os
import json
import urllib.request
import subprocess
import sys
from collections import deque

log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)

# ==============================
# SETTINGS
# ==============================
CAM_W = 960            # camera / stream resolution
CAM_H = 720
PROCESS_W = 320        # resolution used for face recognition
PROCESS_H = 240
JPEG_QUALITY = 85
STREAM_FPS = 20
SHOW_WINDOW = False    # X11 over ssh is too slow, use the web stream instead

SCALE_X = CAM_W / PROCESS_W
SCALE_Y = CAM_H / PROCESS_H

# ==============================
# PINS & PASSWORD
# ==============================
RELAY_PIN = 18                   # relay IN (12V solenoid), physical pin 12
RELAY_ACTIVE_HIGH = True         # HIGH = unlock, LOW = locked
BUTTON_PIN = 17                  # exit button between GPIO17 and GND
USB_KEYPAD_GLOB = "/dev/input/by-id/*event-kbd"
KEYPAD_LOG = True                # log key presses (digits masked)
PASSWORD = "CHANGE_ME"              # set your own PIN
PIN_TIMEOUT = 10                 # clear typed PIN after 10 s idle
MAX_ATTEMPTS = 3
LOCKOUT_SECONDS = 30
OLED_ADDRESS = 0x3C

# buzzer: red -> GPIO27 (pin 13), black -> GND (pin 14)
BUZZER_ENABLED = True
BUZZER_PIN = 27
UNKNOWN_ALARM_SECONDS = 3        # unknown face must stay this long before alarm
UNKNOWN_ALARM_COOLDOWN = 30

# Home Assistant alerts (webhook URLs are kept in ha_alert.conf)
HA_ALERT_ENABLED = True
HA_ALERT_COOLDOWN = 60           # one alert per type within this time
INTRUDER_KEEP_DAYS = 5

# event video clips
CLIP_ENABLED = True
CLIP_PRE = 5                     # seconds before the event
CLIP_POST = 10                   # seconds after the event
CLIP_FPS = 10
CLIP_MAX = 60
CLIP_KEEP_DAYS = 5

# face quality hints on the OLED
QUALITY_GUIDE = True
QUALITY_LOG = True
QUALITY_DELAY = 0.5
UNKNOWN_ALARM_POOR = 10          # wait longer before alarm when image quality is poor
FACE_MIN_PX = 60                 # face height in 320x240 image
FACE_MAX_PX = 170
FACE_DARK = 55                   # mean face brightness 0-255
FACE_DARK_CLEAR = 65
FACE_BRIGHT = 205
FACE_BRIGHT_CLEAR = 195
QUALITY_CONFIRM = 2
FACE_BLUR = 20                   # Laplacian variance
FACE_OFFCENTER = 0.30

# ==============================
# GPIO (pigpio, needs `sudo pigpiod`)
# ==============================
factory = PiGPIOFactory()

# ==============================
# OLED
# ==============================
oled_lock = threading.Lock()
oled = None
try:
    serial = i2c(port=1, address=OLED_ADDRESS)
    oled = ssd1306(serial, width=128, height=64)
    print("[INFO] OLED ready")
except Exception as e:
    print(f"[ERROR] OLED not found: {e}")

FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

def fit_font(text, max_w=124, start=18, minimum=9):
    size = start
    while size >= minimum:
        try:
            font = ImageFont.truetype(FONT_PATH, size)
        except Exception:
            return ImageFont.load_default()
        if font.getlength(text) <= max_w:
            return font
        size -= 1
    return ImageFont.truetype(FONT_PATH, minimum)

_oled_last = None

def oled_show(line1, line2=None):
    global _oled_last
    if oled is None:
        return
    try:
        with oled_lock:
            if _oled_last == ("text", line1, line2):
                return
            _oled_last = ("text", line1, line2)
            with canvas(oled) as d:
                f1 = fit_font(line1, start=18 if line2 is None else 16)
                w1 = f1.getlength(line1)
                if line2:
                    f2 = fit_font(line2, start=18)
                    w2 = f2.getlength(line2)
                    d.text(((128 - w1) // 2, 6), line1, font=f1, fill="white")
                    d.text(((128 - w2) // 2, 34), line2, font=f2, fill="white")
                else:
                    d.text(((128 - w1) // 2, 20), line1, font=f1, fill="white")
    except Exception as e:
        print(f"[ERROR] OLED error: {e}")

def oled_progress(line1, line2, frac):
    """Two lines of text with a progress bar (frac 0.0-1.0)."""
    global _oled_last
    if oled is None:
        return
    filled = int(max(0.0, min(1.0, frac)) * 120)
    key = ("bar", line1, line2, filled)
    try:
        with oled_lock:
            if _oled_last == key:
                return
            _oled_last = key
            with canvas(oled) as d:
                f1 = fit_font(line1, start=15)
                f2 = fit_font(line2, start=13)
                d.text(((128 - f1.getlength(line1)) // 2, 0), line1, font=f1, fill="white")
                d.text(((128 - f2.getlength(line2)) // 2, 22), line2, font=f2, fill="white")
                d.rectangle((2, 46, 125, 60), outline="white")
                if filled > 0:
                    d.rectangle((4, 48, 4 + filled, 58), fill="white")
    except Exception as e:
        print(f"[ERROR] OLED error: {e}")

def oled_idle():
    oled_show("Scan Face", "or Enter PIN")

# status text drawn on the camera stream (admin view only)
stream_banner = {"text": "", "color": (255, 255, 255), "until": 0.0}

def set_banner(text, color, seconds=4.0):
    stream_banner["text"] = text
    stream_banner["color"] = color
    stream_banner["until"] = time.time() + seconds

# ==============================
# HOME ASSISTANT ALERTS
# ==============================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INTRUDER_DIR = os.path.join(BASE_DIR, "intruders")

def _load_ha_url(key="HA_WEBHOOK_URL"):
    try:
        with open(os.path.join(BASE_DIR, "ha_alert.conf")) as f:
            for line in f:
                if line.startswith(key + "="):
                    return line.split("=", 1)[1].strip()
    except Exception as e:
        print(f"[WARN] Cannot read ha_alert.conf ({e}) - HA alerts disabled")
    return None

HA_WEBHOOK_URL = _load_ha_url() if HA_ALERT_ENABLED else None
HA_HEALTH_URL = _load_ha_url("HA_HEALTH_URL") if HA_ALERT_ENABLED else None
if HA_WEBHOOK_URL:
    print("[INFO] HA alerts ready")
_last_alert = {}

def _post_ha(url, payload, label):
    if not url:
        return
    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            if label:
                print(f"[HA] {label} ({r.status})")
    except Exception as e:
        print(f"[WARN] HA {label or 'heartbeat'} failed: {e}")

def log_unlock(method, who=None):
    """Send unlock event to the HA logbook (no phone notification)."""
    threading.Thread(target=_post_ha, args=(HA_WEBHOOK_URL,
        {"kind": "unlock", "method": method, "who": who or "", "time": time.strftime("%-I:%M %p")},
        f"Unlock logged ({method})"), daemon=True).start()

# Pi health report to HA every minute
HEALTH_INTERVAL = 60
last_fps = 0.0

def _pi_health():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            temp = int(f.read().strip()) / 1000.0
    except Exception:
        temp = 0.0
    try:
        thr = int(subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True,
                                 timeout=3).stdout.strip().split("=")[1], 16)
    except Exception:
        thr = -1
    if thr == -1:
        power = "Power ?"
    elif thr & 0x1:
        power = "UNDERVOLTAGE now"
    elif thr & 0x4:
        power = "Throttled now"
    elif thr & 0x10000:
        power = "Undervoltage earlier"
    else:
        power = "Power OK"
    try:
        with open("/proc/uptime") as f:
            up = int(float(f.read().split()[0]))
        load = os.getloadavg()[0]
    except Exception:
        up, load = 0, 0.0
    upt = f"{up // 86400}d {up % 86400 // 3600}h" if up >= 86400 else f"{up // 3600}h {up % 3600 // 60}m"
    status = f"{power} · {last_fps:.0f} FPS · load {load:.1f} · up {upt}"
    return {"temp": round(temp, 1), "throttled": thr, "status": status}

def _health_loop():
    while True:
        _post_ha(HA_HEALTH_URL, _pi_health(), None)
        time.sleep(HEALTH_INTERVAL)

if HA_HEALTH_URL:
    threading.Thread(target=_health_loop, daemon=True).start()
    print("[INFO] HA health report ready")

def cleanup_intruders():
    try:
        cutoff = time.time() - INTRUDER_KEEP_DAYS * 86400
        n = 0
        for p in glob.glob(os.path.join(INTRUDER_DIR, "*.jpg")):
            if os.path.getmtime(p) < cutoff:
                os.remove(p)
                n += 1
        if n:
            print(f"[INFO] Deleted {n} old event photos")
    except Exception as e:
        print(f"[WARN] Intruder cleanup failed: {e}")

cleanup_intruders()

def _alert_worker(kind, title, message, jpg, event="", when=""):
    if jpg:
        try:
            os.makedirs(INTRUDER_DIR, exist_ok=True)
            fn = os.path.join(INTRUDER_DIR, time.strftime("%Y%m%d_%H%M%S") + f"_{kind}.jpg")
            with open(fn, "wb") as f:
                f.write(jpg)
            print(f"[INFO] Event photo saved: intruders/{os.path.basename(fn)}")
        except Exception as e:
            print(f"[WARN] Could not save event photo: {e}")
        cleanup_intruders()
    if HA_WEBHOOK_URL:
        try:
            body = json.dumps({"kind": kind, "title": title, "message": message,
                               "event": event, "time": when}).encode()
            req = urllib.request.Request(HA_WEBHOOK_URL, data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as r:
                print(f"[HA] Alert '{kind}' sent ({r.status})")
        except Exception as e:
            print(f"[WARN] HA alert failed: {e}")

def send_alert(kind, title, message, frame=None):
    """Send alert to HA in a background thread (with cooldown per type)."""
    now = time.time()
    if now - _last_alert.get(kind, 0) < HA_ALERT_COOLDOWN:
        return
    _last_alert[kind] = now
    jpg = None
    if frame is not None:
        try:
            ok, b = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            jpg = b.tobytes() if ok else None
        except Exception:
            jpg = None
    when = time.strftime("%-I:%M %p")
    # event id = clip name, so the clip notification can replace this one
    event = start_clip(kind, title, message, when) or time.strftime("%Y%m%d_%H%M%S")
    threading.Thread(target=_alert_worker, args=(kind, title, message, jpg, event, when), daemon=True).start()

# ==============================
# EVENT CLIP RECORDING
# keeps the last few seconds of stream frames in memory,
# on an event saves buffer + next 10 s as MP4 (hardware H.264)
# ==============================
CLIP_DIR = os.path.join(BASE_DIR, "clips")
clip_lock = threading.Lock()
clip_buffer = deque(maxlen=CLIP_PRE * CLIP_FPS)
clip_rec = None
_last_clip_frame = 0.0

def start_clip(kind, title="", message="", when=""):
    """Start or extend a recording. Returns the event id."""
    global clip_rec
    if not CLIP_ENABLED:
        return None
    now = time.time()
    with clip_lock:
        if clip_rec is not None:
            # already recording, just extend it
            clip_rec["end"] = min(now + CLIP_POST, clip_rec["start"] + CLIP_MAX)
            if kind not in clip_rec["kinds"]:
                clip_rec["kinds"].append(kind)
            return clip_rec["name"]
        clip_rec = {"name": time.strftime("%Y%m%d_%H%M%S"), "kinds": [kind], "start": now,
                    "end": now + CLIP_POST, "frames": list(clip_buffer),
                    "title": title, "message": message, "when": when}
        name = clip_rec["name"]
    print(f"[CLIP] Recording started ({kind}): {CLIP_PRE}s before + {CLIP_POST}s after")
    return name

def clip_add_frame(jpg_bytes, now):
    global clip_rec, _last_clip_frame
    if not CLIP_ENABLED or now - _last_clip_frame < 1.0 / CLIP_FPS:
        return
    _last_clip_frame = now
    done = None
    with clip_lock:
        clip_buffer.append(jpg_bytes)
        if clip_rec is not None:
            clip_rec["frames"].append(jpg_bytes)
            if now >= clip_rec["end"]:
                done, clip_rec = clip_rec, None
    if done:
        threading.Thread(target=_write_clip, args=(done,), daemon=True).start()

def cleanup_clips():
    try:
        cutoff = time.time() - CLIP_KEEP_DAYS * 86400
        for p in glob.glob(os.path.join(CLIP_DIR, "*.mp4")):
            if os.path.getmtime(p) < cutoff:
                os.remove(p)
    except Exception as e:
        print(f"[WARN] Clip cleanup failed: {e}")

def _write_clip(rec):
    frames = rec["frames"]
    name = f"{rec['name']}_{'_'.join(rec['kinds'])}.mp4"
    try:
        os.makedirs(CLIP_DIR, mode=0o700, exist_ok=True)
        out = os.path.join(CLIP_DIR, name)
        cmd = ["nice", "-n", "10", "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
               "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", str(CLIP_FPS), "-i", "-",
               "-c:v", "h264_v4l2m2m", "-b:v", "2M", "-pix_fmt", "yuv420p",
               "-movflags", "+faststart", out + ".tmp.mp4"]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        _, err = p.communicate(b"".join(frames), timeout=120)
        if p.returncode != 0:
            print(f"[WARN] Clip encoding failed: {err.decode(errors='ignore')[:200]}")
            return
        os.replace(out + ".tmp.mp4", out)
        os.chmod(out, 0o600)
        secs = len(frames) / CLIP_FPS
        print(f"[CLIP] Clip saved: clips/{name} ({secs:.0f}s, {os.path.getsize(out) // 1024} KB)")
        cleanup_clips()
        if HA_WEBHOOK_URL:
            body = json.dumps({"kind": "clip", "clip": name, "seconds": round(secs),
                               "event": rec["name"], "title": rec.get("title", ""),
                               "message": rec.get("message", ""), "time": rec.get("when", "")}).encode()
            req = urllib.request.Request(HA_WEBHOOK_URL, data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as r:
                print(f"[HA] Clip sent to HA ({r.status})")
    except Exception as e:
        print(f"[WARN] Clip recording failed: {e}")

cleanup_clips()

# keeps important messages (Access Denied, Wrong PIN...) on the OLED for a while
oled_hold = {"until": 0.0}

def hold_oled(seconds):
    oled_hold["until"] = max(oled_hold["until"], time.time() + seconds)

TIP_CLOSER = ("Move", "Closer")
TIP_BACK = ("Move", "Back")
TIP_DARK = ("Too Dark", "Need Light")
TIP_BRIGHT = ("Too Bright", "Avoid Glare")
TIP_CENTER = ("Center", "Your Face")
TIP_STILL = ("Hold", "Still")

q_state = {"shown": None, "cand": None, "count": 0}

def stable_tip(new):
    """Only change the hint after it repeats QUALITY_CONFIRM times (stops flicker)."""
    if new == q_state["shown"]:
        q_state["cand"], q_state["count"] = None, 0
        return q_state["shown"]
    if new == q_state["cand"]:
        q_state["count"] += 1
    else:
        q_state["cand"], q_state["count"] = new, 1
    if q_state["count"] >= QUALITY_CONFIRM:
        q_state["shown"], q_state["cand"], q_state["count"] = new, None, 0
    return q_state["shown"]

def reset_tip():
    q_state["shown"], q_state["cand"], q_state["count"] = None, None, 0

def face_quality(frame, locations):
    """Check the biggest face. Returns (hint or None, measurement text)."""
    prev = q_state["shown"]
    top, right, bottom, left = max(locations, key=lambda l: (l[2] - l[0]) * (l[1] - l[3]))
    h = bottom - top
    small = cv2.resize(frame, (PROCESS_W, PROCESS_H), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    crop = gray[max(0, top):max(0, bottom), max(0, left):max(0, right)]
    if crop.size == 0:
        return None, "empty crop"
    bright = float(crop.mean())
    sharp = float(cv2.Laplacian(crop, cv2.CV_64F).var())
    off = abs((left + right) / 2.0 - PROCESS_W / 2.0) / PROCESS_W
    m = f"height={h}px bright={bright:.0f} sharp={sharp:.0f} offset={off:.2f}"
    if h < FACE_MIN_PX + (8 if prev == TIP_CLOSER else 0):
        return TIP_CLOSER, m
    if h > FACE_MAX_PX - (8 if prev == TIP_BACK else 0):
        return TIP_BACK, m
    if bright < (FACE_DARK_CLEAR if prev == TIP_DARK else FACE_DARK):
        return TIP_DARK, m
    if bright > (FACE_BRIGHT_CLEAR if prev == TIP_BRIGHT else FACE_BRIGHT):
        return TIP_BRIGHT, m
    if off > FACE_OFFCENTER - (0.05 if prev == TIP_CENTER else 0):
        return TIP_CENTER, m
    if sharp < FACE_BLUR:
        return TIP_STILL, m
    return None, m

# ==============================
# RELAY + 12V SOLENOID
# relay off = locked, relay on = unlocked
# ==============================
relay = DigitalOutputDevice(
    RELAY_PIN,
    active_high=RELAY_ACTIVE_HIGH,
    initial_value=False,
    pin_factory=factory
)

# ==============================
# BUZZER
# ==============================
buzzer = None
buzzer_lock = threading.Lock()
if BUZZER_ENABLED:
    try:
        buzzer = DigitalOutputDevice(BUZZER_PIN, initial_value=False, pin_factory=factory)
        print(f"[INFO] Buzzer ready (GPIO{BUZZER_PIN})")
    except Exception as e:
        print(f"[ERROR] Buzzer setup failed: {e}")

def _buzz_pattern(pattern):
    """pattern = list of (on_seconds, off_seconds)"""
    if buzzer is None or not buzzer_lock.acquire(blocking=False):
        return
    try:
        for on_s, off_s in pattern:
            buzzer.on()
            time.sleep(on_s)
            buzzer.off()
            time.sleep(off_s)
    except Exception as e:
        print(f"[ERROR] Buzzer error: {e}")
    finally:
        try:
            buzzer.off()
        except Exception:
            pass
        buzzer_lock.release()

def buzz(kind):
    patterns = {
        "wrong_pin": [(0.15, 0.15), (0.15, 0.0)],
        "lockout":   [(3.0, 0.0)],
        "unknown":   [(0.4, 0.2), (0.4, 0.2), (0.4, 0.0)],
        "spoof":     [(2.0, 0.0)],
    }
    threading.Thread(target=_buzz_pattern, args=(patterns.get(kind, [(0.3, 0.0)]),), daemon=True).start()

# ==============================
# UNLOCK
# ==============================
UNLOCK_DURATION = 5    # solenoid on time, keep short so it doesn't overheat
COOLDOWN = 10
servo_lock = threading.Lock()
is_unlocking = False
last_unlock_time = 0
unlock_count = 0       # increases on every real unlock

def unlock_door(title="Welcome Home", line2=None, method="face"):
    global is_unlocking, last_unlock_time, unlock_count
    with servo_lock:
        if is_unlocking:
            return
        is_unlocking = True
        unlock_count += 1
    log_unlock(method, line2)
    try:
        print(f"[INFO] Door unlocked: {title} {line2 or ''}")
        if time.time() >= stream_banner["until"]:
            set_banner(f"OPEN: {title} {line2 or ''}".strip(), (0, 255, 0))
        oled_show(title, line2)
        relay.on()
        time.sleep(UNLOCK_DURATION)
    except Exception as e:
        print(f"[ERROR] Relay error: {e}")
    finally:
        relay.off()            # always lock again, even on error
        last_unlock_time = time.time()
        is_unlocking = False
        oled_idle()

# ==============================
# EXIT BUTTON
# ==============================
def on_exit_button():
    if is_unlocking:
        return
    print("[INFO] Exit button pressed")
    threading.Thread(target=unlock_door, args=("Good Bye !", None, "exit button"), daemon=True).start()

exit_button = Button(BUTTON_PIN, pull_up=True, bounce_time=0.05, pin_factory=factory)
exit_button.when_pressed = on_exit_button

# ==============================
# USB KEYPAD
# read raw events from /dev/input (no evdev library needed)
# ==============================
_EV_FMT = "llHHi"
_EV_SIZE = struct.calcsize(_EV_FMT)
_EVIOCGRAB = 0x40044590           # grab keypad so the PIN doesn't go to the console
_KEYMAP = {
    82: "0", 79: "1", 80: "2", 81: "3", 75: "4", 76: "5", 77: "6", 71: "7", 72: "8", 73: "9",
    11: "0", 2: "1", 3: "2", 4: "3", 5: "4", 6: "5", 7: "6", 8: "7", 9: "8", 10: "9",
    96: "ENTER", 28: "ENTER",
    14: "BACK",
    55: "CLEAR", 74: "CLEAR", 98: "CLEAR", 1: "CLEAR",
}

def _open_keypad():
    for path in sorted(glob.glob(USB_KEYPAD_GLOB)):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            continue
        try:
            fcntl.ioctl(fd, _EVIOCGRAB, 1)
        except OSError:
            pass
        print(f"[INFO] USB keypad ready: {os.path.realpath(path)} ({os.path.basename(path)})")
        return fd
    return None

def _read_keys(fd, timeout):
    """Return list of keys pressed (ignores key release and repeat)."""
    r, _, _ = select.select([fd], [], [], timeout)
    if not r:
        return []
    data = os.read(fd, _EV_SIZE * 64)
    if not data:
        raise OSError("keypad closed")
    keys = []
    for i in range(0, len(data) - _EV_SIZE + 1, _EV_SIZE):
        _, _, typ, code, val = struct.unpack_from(_EV_FMT, data, i)
        if typ == 1 and val == 1 and code in _KEYMAP:
            keys.append(_KEYMAP[code])
    return keys

def _drain(fd):
    try:
        while _read_keys(fd, 0):
            pass
    except OSError:
        pass

def keypad_worker():
    buf = ""
    last_key_time = 0
    attempts = 0
    lockout_until = 0
    fd = None
    warned = False
    seen_unlocks = unlock_count

    while running:
        # reset wrong PIN count after any unlock
        if unlock_count != seen_unlocks:
            seen_unlocks = unlock_count
            if attempts:
                print(f"[INFO] Door opened - wrong PIN count reset ({attempts} -> 0)")
                attempts = 0

        if fd is None:
            fd = _open_keypad()
            if fd is None:
                if not warned:
                    print("[WARN] USB keypad not found - retrying every 3 s")
                    warned = True
                time.sleep(3)
                continue
            warned = False

        now = time.time()
        if is_unlocking or now < lockout_until:
            buf = ""
            _drain(fd)
            if now < lockout_until and not is_unlocking and not blink_state["waiting_blink"]:
                oled_show("Locked", f"{int(lockout_until - now) + 1}s")
            time.sleep(0.1)
            continue
        if lockout_until:
            lockout_until = 0
            print("[INFO] Keypad lockout ended")
            if not is_unlocking and not blink_state["waiting_blink"]:
                oled_idle()

        try:
            keys = _read_keys(fd, 0.2)
        except OSError:
            print("[WARN] USB keypad unplugged")
            try:
                os.close(fd)
            except OSError:
                pass
            fd, buf = None, ""
            oled_idle()
            continue

        if not keys:
            if buf and time.time() - last_key_time > PIN_TIMEOUT:
                buf = ""
                oled_idle()
            continue

        for key in keys:
            last_key_time = time.time()
            if KEYPAD_LOG:
                key_type = "digit" if key.isdigit() else key
                pin_len = len(buf) + 1 if key.isdigit() and len(buf) < 8 else (max(len(buf) - 1, 0) if key == "BACK" else (0 if key == "CLEAR" else len(buf)))
                print(f"[KEYPAD] {key_type:<6} -> PIN: {'*' * pin_len}", flush=True)
            if key == "CLEAR":
                buf = ""
                oled_idle()
            elif key == "BACK":
                buf = buf[:-1]
                if buf:
                    oled_show("Enter PIN", "*" * len(buf))
                else:
                    oled_idle()
            elif key == "ENTER":
                if not buf:
                    continue
                if buf == PASSWORD:
                    attempts = 0
                    buf = ""
                    unlock_door("Welcome Home", None, "PIN")
                else:
                    attempts += 1
                    buf = ""
                    print(f"[WARN] Wrong PIN ({attempts}/{MAX_ATTEMPTS})")
                    hold_oled(2.5)
                    oled_show("Wrong PIN", f"{MAX_ATTEMPTS - attempts} tries left" if attempts < MAX_ATTEMPTS else "Locked")
                    set_banner(f"WRONG PIN {attempts}/{MAX_ATTEMPTS}", (0, 0, 255))
                    if attempts < MAX_ATTEMPTS:
                        buzz("wrong_pin")
                    time.sleep(2)
                    if attempts >= MAX_ATTEMPTS:
                        attempts = 0
                        lockout_until = time.time() + LOCKOUT_SECONDS
                        print(f"[WARN] Keypad locked for {LOCKOUT_SECONDS}s")
                        hold_oled(LOCKOUT_SECONDS)
                        set_banner(f"KEYPAD LOCKED {LOCKOUT_SECONDS}s", (0, 0, 255), LOCKOUT_SECONDS)
                        with lock:
                            snap = latest_frame.copy() if latest_frame is not None else None
                        send_alert("lockout", "Keypad locked",
                                   f"Wrong PIN entered {MAX_ATTEMPTS} times. Keypad locked for {LOCKOUT_SECONDS} s.", snap)
                        buzz("lockout")
                        oled_show("Locked", f"{LOCKOUT_SECONDS}s")
                    else:
                        oled_idle()
                _drain(fd)
                break
            else:
                if len(buf) < 8:
                    buf += key
                oled_show("Enter PIN", "*" * len(buf))

    if fd is not None:
        try:
            fcntl.ioctl(fd, _EVIOCGRAB, 0)
            os.close(fd)
        except OSError:
            pass

# ==============================
# BLINK DETECTION
# ==============================
EAR_THRESHOLD = 0.23
BLINK_CONSEC_FRAMES = 2
REQUIRED_BLINKS = 1
BLINK_TIMEOUT = 8.0
BLINK_DROP_RATIO = 0.78
DEBUG_EAR = False
WINDOW_FPS = 5

def eye_aspect_ratio(eye):
    A = np.linalg.norm(np.array(eye[1]) - np.array(eye[5]))
    B = np.linalg.norm(np.array(eye[2]) - np.array(eye[4]))
    C = np.linalg.norm(np.array(eye[0]) - np.array(eye[3]))
    return (A + B) / (2.0 * C)

# A photo on a phone that is shaken or tilted can look like a blink.
# In a real blink only the eyes move, so compare the face shape with
# the last open-eye frame and reject if the face moved too much.
BLINK_MAX_SCALE_CHANGE = 0.12
BLINK_MAX_SHIFT = 0.12
BLINK_MAX_VRATIO_CHANGE = 0.10
BLINK_CLOSE_RATIO = 0.72
BLINK_OPEN_RATIO = 0.85

def face_geometry(lm):
    """Returns (jaw width, nose tip position, face height/width ratio). Eye points not used."""
    chin = np.array(lm["chin"], dtype=np.float32)
    bridge = np.array(lm["nose_bridge"], dtype=np.float32)
    nose = np.mean(np.array(lm["nose_tip"], dtype=np.float32), axis=0)
    width = float(np.linalg.norm(chin[0] - chin[-1])) + 1e-6
    height = float(np.linalg.norm(bridge[0] - chin[len(chin) // 2]))
    return width, nose, height / width

def geometry_stable(cur, ref):
    """Returns (ok, reason)."""
    if ref is None:
        return False, "no open-eye reference"
    iod, mid, vr = cur
    r_iod, r_mid, r_vr = ref
    d_scale = abs(iod / r_iod - 1)
    d_shift = float(np.linalg.norm(mid - r_mid)) / r_iod
    d_tilt = abs(vr / r_vr - 1)
    info = f"(size {d_scale * 100:.0f}% move {d_shift * 100:.0f}% tilt {d_tilt * 100:.0f}%)"
    if d_scale > BLINK_MAX_SCALE_CHANGE:
        return False, f"face size changed {info}"
    if d_shift > BLINK_MAX_SHIFT:
        return False, f"face moved {info}"
    if d_tilt > BLINK_MAX_VRATIO_CHANGE:
        return False, f"face tilted {info}"
    if DEBUG_EAR:
        print(f"[BLINK-OK] geometry stable {info}")
    return True, ""

# ==============================
# LOAD KNOWN FACES
# ==============================
with open("encodings.pickle", "rb") as f:
    data = pickle.load(f)
known_encodings = data["encodings"]
known_names = data["names"]
print(f"[INFO] Loaded {len(known_names)} known face encodings")

# ==============================
# ANTI-SPOOFING (MiniFASNet, ONNX models run with cv2.dnn)
# ==============================
FAS_ENABLED = True
FAS_DIR = "anti_spoof_models"
FAS_MODELS = [
    ("2.7_80x80_MiniFASNetV2.onnx", 2.7),
    ("4_0_0_80x80_MiniFASNetV1SE.onnx", 4.0),
]
FAS_THRESHOLD = 0.80     # average real score needed to unlock
FAS_MIN_SAMPLES = 4
FAS_MIN_EACH = 0.55      # every sample must be above this
FAS_BOX_EXPAND_UP = 0.15
FAS_CALIBRATE = False    # True = only log scores, no unlock

fas_nets = []
if FAS_ENABLED:
    try:
        for fname, scale in FAS_MODELS:
            fas_nets.append((cv2.dnn.readNetFromONNX(f"{FAS_DIR}/{fname}"), scale))
        print(f"[INFO] Anti-spoof ready ({len(fas_nets)} MiniFASNet models)")
    except Exception as e:
        fas_nets = []
        print(f"[ERROR] Anti-spoof models failed to load, anti-spoof disabled: {e}")

def fas_crop(img, bbox, scale, out_w=80, out_h=80):
    """Crop around the face, same as the original MiniFASNet repo. bbox = [x, y, w, h]."""
    src_h, src_w = img.shape[:2]
    x, y, box_w, box_h = bbox
    scale = min((src_h - 1) / box_h, min((src_w - 1) / box_w, scale))
    new_w, new_h = box_w * scale, box_h * scale
    cx, cy = box_w / 2 + x, box_h / 2 + y
    x1, y1 = cx - new_w / 2, cy - new_h / 2
    x2, y2 = cx + new_w / 2, cy + new_h / 2
    if x1 < 0:
        x2 -= x1; x1 = 0
    if y1 < 0:
        y2 -= y1; y1 = 0
    if x2 > src_w - 1:
        x1 -= x2 - src_w + 1; x2 = src_w - 1
    if y2 > src_h - 1:
        y1 -= y2 - src_h + 1; y2 = src_h - 1
    x1, y1, x2, y2 = int(x1), int(y1), int(x2), int(y2)
    return cv2.resize(img[y1:y2 + 1, x1:x2 + 1], (out_w, out_h))

def fas_real_score(frame_bgr, loc):
    """loc = (top, right, bottom, left) in process coordinates. Returns real score 0..1."""
    top, right, bottom, left = loc
    x = left * SCALE_X
    w = (right - left) * SCALE_X
    h = (bottom - top) * SCALE_Y
    y = top * SCALE_Y - h * FAS_BOX_EXPAND_UP
    h = h * (1 + FAS_BOX_EXPAND_UP)
    y = max(0, y)
    total = np.zeros(3, dtype=np.float32)
    per_model = []
    for net, scale in fas_nets:
        patch = fas_crop(frame_bgr, [x, y, w, h], scale)
        blob = patch.transpose(2, 0, 1)[None].astype(np.float32)
        net.setInput(blob)
        logits = net.forward()[0]
        e = np.exp(logits - logits.max())
        p = e / e.sum()
        per_model.append(p)
        total += p
    score = float(total[1] / len(fas_nets))   # class 1 = real
    if FAS_CALIBRATE:
        parts = "  ".join(f"m{s}: real={p[1]:.2f} c0={p[0]:.2f} c2={p[2]:.2f}"
                          for (_, s), p in zip(fas_nets, per_model))
        print(f"[FASLOG] {time.strftime('%H:%M:%S')} box={int(w)}x{int(h)}  {parts}  => avg={score:.2f}")
    return score

# ==============================
# CAMERA
# ==============================
picam2 = Picamera2()
config = picam2.create_preview_configuration(
    main={"size": (CAM_W, CAM_H), "format": "RGB888"},
    buffer_count=3
)
picam2.configure(config)
picam2.start()
time.sleep(2)

# ==============================
# SHARED VARIABLES
# ==============================
lock = threading.Lock()
latest_frame = None
frame_id = 0
face_locations = []
face_names = []
running = True

output_jpg = None
output_lock = threading.Lock()

blink_state = {
    "waiting_blink": False,
    "blink_count": 0,
    "consec_low": 0,
    "start_time": 0,
    "who": "",
    "baseline": 0.0,
    "fas_scores": [],
    "last_fas_time": 0.0,
    "ref_geo": None,
    "rejects": 0,
    "ear_hist": []
}

fas_result = {"score": None, "time": 0.0}

# ==============================
# RECOGNITION THREAD
# ==============================
def recognition_worker():
    global face_locations, face_names
    last_processed_id = -1
    while running:
        with lock:
            if latest_frame is None or frame_id == last_processed_id:
                frame = None
            else:
                frame = latest_frame.copy()
                last_processed_id = frame_id
        if frame is None:
            time.sleep(0.01)
            continue

        # picamera2 "RGB888" is actually BGR order
        small = cv2.resize(frame, (PROCESS_W, PROCESS_H), interpolation=cv2.INTER_AREA)
        rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)

        locations = face_recognition.face_locations(rgb, number_of_times_to_upsample=1, model="hog")
        encodings = face_recognition.face_encodings(rgb, locations, num_jitters=1)

        names = []
        for encoding in encodings:
            if len(known_encodings) == 0:
                names.append("Unknown")
                continue
            distances = face_recognition.face_distance(known_encodings, encoding)
            best_index = distances.argmin()
            name = known_names[best_index] if distances[best_index] < 0.50 else "Unknown"
            names.append(name)

        # anti-spoof check on the biggest known face
        fas_score = None
        if fas_nets:
            known_locs = [l for l, n in zip(locations, names) if n != "Unknown"]
            if known_locs:
                biggest = max(known_locs, key=lambda l: (l[2] - l[0]) * (l[1] - l[3]))
                try:
                    fas_score = fas_real_score(frame, biggest)
                except Exception as e:
                    print(f"[WARN] Anti-spoof error: {e}")

        with lock:
            face_locations = locations
            face_names = names
            if fas_score is not None:
                fas_result["score"] = fas_score
                fas_result["time"] = time.time()

worker = threading.Thread(target=recognition_worker, daemon=True)
worker.start()

keypad_thread = threading.Thread(target=keypad_worker, daemon=True)
keypad_thread.start()

# ==============================
# MJPEG STREAM
# ==============================
app = Flask(__name__)

def generate_mjpeg():
    last_jpg = None
    while True:
        with output_lock:
            jpg = output_jpg
        if jpg is None or jpg is last_jpg:
            time.sleep(0.03)
            continue
        last_jpg = jpg
        yield (b'--frame\r\n'
               b'Content-Type: image/jpeg\r\n'
               b'Content-Length: ' + str(len(jpg)).encode() + b'\r\n\r\n' +
               jpg + b'\r\n')

@app.route('/video')
def video_feed():
    return Response(generate_mjpeg(),
                    mimetype='multipart/x-mixed-replace; boundary=frame')

@app.route('/snapshot')
def snapshot():
    with output_lock:
        jpg = output_jpg
    if jpg is None:
        return "No frame", 503
    return Response(jpg, mimetype='image/jpeg')

@app.route('/')
def index():
    return '''
    <html><body style="margin:0;background:#000">
    <img src="/video" width="100%">
    </body></html>
    '''

def start_stream():
    app.run(host='0.0.0.0', port=8080, threaded=True, use_reloader=False)

# USE_RELAY = True: stream is served by stream_relay.py (separate process),
# this script only writes frames to /dev/shm
USE_RELAY = True
RELAY_FRAME_FILE = "/dev/shm/door_cam.jpg"

def publish_frame(jpg_bytes):
    tmp = RELAY_FRAME_FILE + ".tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(jpg_bytes)
        os.replace(tmp, RELAY_FRAME_FILE)
    except OSError as e:
        print(f"[WARN] Could not write relay frame: {e}")

if USE_RELAY:
    print(f"[INFO] Stream ready (via stream_relay.py): http://<PI_IP>:8080/video")
else:
    threading.Thread(target=start_stream, daemon=True).start()
    print("[INFO] Stream ready: http://<PI_IP>:8080/video")

# ==============================
# MAIN LOOP
# ==============================
fps_count = 0
fps_start = time.time()
last_stream_time = 0
last_window_time = 0
stream_interval = 1.0 / STREAM_FPS

oled_idle()

# ==============================
# CAMERA WATCHDOG
# if no new frame for WATCHDOG_TIMEOUT seconds, lock the door and restart the script
# ==============================
WATCHDOG_TIMEOUT = 15
last_loop_time = time.time()

def camera_watchdog():
    import os, sys, subprocess
    while running:
        time.sleep(2)
        stuck = time.time() - last_loop_time
        if stuck > WATCHDOG_TIMEOUT:
            n = int(os.environ.get("DOOR_RESTARTS", "0")) + 1
            print(f"[WATCHDOG] No camera frame for {stuck:.0f}s -> restarting script (restart #{n})")
            t = threading.Thread(target=relay.off, daemon=True)
            t.start()
            t.join(timeout=2)
            try:
                subprocess.run(["pigs", "w", str(RELAY_PIN), "1" if not RELAY_ACTIVE_HIGH else "0"], timeout=3)
                if BUZZER_ENABLED:
                    subprocess.run(["pigs", "w", str(BUZZER_PIN), "0"], timeout=3)
            except Exception:
                pass
            os.environ["DOOR_RESTARTS"] = str(n)
            sys.stdout.flush()
            sys.stderr.flush()
            time.sleep(1)
            os.execv(sys.executable, [sys.executable, "-u", os.path.abspath(sys.argv[0])] + sys.argv[1:])

threading.Thread(target=camera_watchdog, daemon=True).start()

unknown_since = None
last_unknown_alarm = 0
last_quality_time = 0
last_quality_log = 0
quality_tip = None
quality_shown = False
blink_tip = None

try:
    while True:
        frame = picam2.capture_array()
        last_loop_time = time.time()
        if frame.ndim == 3 and frame.shape[2] == 4:
            frame = frame[:, :, :3]

        with lock:
            latest_frame = frame.copy()
            frame_id += 1
            locations = list(face_locations)
            names = list(face_names)

        current_time = time.time()
        known_face_detected = any(name != "Unknown" for name in names)

        only_unknown = bool(names) and not known_face_detected

        # ---- face quality hints ----
        if QUALITY_GUIDE and only_unknown and locations and not blink_state["waiting_blink"] and not is_unlocking:
            if current_time - last_quality_time >= 0.5:
                last_quality_time = current_time
                try:
                    raw_tip, qm = face_quality(frame, locations)
                except Exception as e:
                    raw_tip, qm = None, f"error {e}"
                prev_tip = quality_tip
                quality_tip = stable_tip(raw_tip)
                if QUALITY_LOG and current_time - last_quality_log >= 2.0:
                    last_quality_log = current_time
                    print(f"[QUALITY] {qm} -> {' '.join(raw_tip) if raw_tip else 'OK'} (OLED: {' '.join(quality_tip) if quality_tip else 'Scan Face'})")
                if quality_tip != prev_tip:
                    print(f"[QUALITY->OLED] {' '.join(quality_tip) if quality_tip else 'OK (Scan Face)'}")
            if current_time >= oled_hold["until"]:
                if quality_tip and unknown_since and current_time - unknown_since >= QUALITY_DELAY:
                    oled_show(*quality_tip)
                    quality_shown = True
                elif quality_shown:
                    oled_idle()
                    quality_shown = False
        else:
            quality_tip = None
            if not names and not blink_state["waiting_blink"]:
                reset_tip()
            if quality_shown and not blink_state["waiting_blink"] and not is_unlocking \
                    and current_time >= oled_hold["until"]:
                oled_idle()
            quality_shown = False

        # ---- unknown face alarm ----
        # only when an unknown face stays in front of the camera for a while
        alarm_after = UNKNOWN_ALARM_POOR if quality_tip else UNKNOWN_ALARM_SECONDS
        if only_unknown and not blink_state["waiting_blink"] and not is_unlocking:
            if unknown_since is None:
                unknown_since = current_time
            elif (current_time - unknown_since >= alarm_after
                  and current_time - last_unknown_alarm >= UNKNOWN_ALARM_COOLDOWN):
                print(f"[ALERT] Unknown face at the door ({current_time - unknown_since:.0f}s) -> buzzer")
                hold_oled(3.0)
                oled_show("Access", "Denied")
                set_banner("UNKNOWN", (0, 0, 255))
                buzz("unknown")
                send_alert("unknown", "Unknown visitor at the door",
                           f"Someone unrecognised stayed {current_time - unknown_since:.0f} s. Alarm sounded, door locked.",
                           frame)
                last_unknown_alarm = current_time
                threading.Timer(3.0, oled_idle).start()
        else:
            unknown_since = None

        # ---- blink + unlock ----
        # when the eyes close the face often shows as Unknown for a moment,
        # so once a face is recognised we keep waiting for the blink until timeout
        can_unlock = not is_unlocking and (current_time - last_unlock_time) > COOLDOWN

        if not can_unlock:
            blink_state["waiting_blink"] = False
        else:
            if not blink_state["waiting_blink"] and known_face_detected:
                blink_state["waiting_blink"] = True
                blink_state["blink_count"] = 0
                blink_state["consec_low"] = 0
                blink_state["start_time"] = current_time
                blink_state["baseline"] = 0.0
                blink_state["fas_scores"] = []
                blink_state["last_fas_time"] = current_time
                blink_state["ref_geo"] = None
                blink_state["rejects"] = 0
                blink_state["ear_hist"] = []
                blink_state["who"] = next((n for n in names if n != "Unknown"), "")
                print(f"[INFO] Face recognised ({blink_state['who']}) -> waiting for blink")
                oled_progress(f"Hi {blink_state['who']}!", f"Blink Eyes {int(BLINK_TIMEOUT)}s", 0.0)
                blink_tip = q_state["shown"]
                last_quality_time = 0

            if blink_state["waiting_blink"]:
                landmarks_list = []
                if locations:
                    try:
                        small = cv2.resize(frame, (PROCESS_W, PROCESS_H), interpolation=cv2.INTER_AREA)
                        rgb_small = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
                        biggest = max(locations, key=lambda l: (l[2] - l[0]) * (l[1] - l[3]))
                        landmarks_list = face_recognition.face_landmarks(rgb_small, [biggest])
                    except Exception as e:
                        print(f"[WARN] Landmark error: {e}")

                if landmarks_list:
                    lm = landmarks_list[0]
                    ear_l = eye_aspect_ratio(lm["left_eye"])
                    ear_r = eye_aspect_ratio(lm["right_eye"])
                    ear = (ear_l + ear_r) / 2.0
                    geo = face_geometry(lm)
                    # baseline = normal open-eye EAR (70th percentile of last 20 readings)
                    hist = blink_state["ear_hist"]
                    blink_state["baseline"] = float(np.percentile(hist[-20:], 70)) if len(hist) >= 3 else max(ear, 0.25)
                    closed_limit = max(0.18, blink_state["baseline"] * BLINK_CLOSE_RATIO)
                    open_limit = blink_state["baseline"] * BLINK_OPEN_RATIO
                    if ear >= closed_limit and blink_state["consec_low"] == 0:
                        hist.append(ear)
                    if DEBUG_EAR:
                        print(f"[DEBUG] EAR={ear:.3f} (L{ear_l:.2f} R{ear_r:.2f}) baseline={blink_state['baseline']:.3f} closed<{closed_limit:.3f}")

                    # both eyes must close together
                    both_closed = ear_l < closed_limit * 1.05 and ear_r < closed_limit * 1.05
                    if ear < closed_limit and both_closed:
                        ok, why = geometry_stable(geo, blink_state["ref_geo"])
                        if ok:
                            blink_state["consec_low"] += 1
                        else:
                            if blink_state["consec_low"] == 0 or DEBUG_EAR:
                                print(f"[BLINK-REJECT] eyes look closed but {why} -> not a blink")
                            blink_state["consec_low"] = 0
                            blink_state["rejects"] += 1
                    elif ear >= open_limit:
                        if blink_state["consec_low"] >= BLINK_CONSEC_FRAMES:
                            ok, why = geometry_stable(geo, blink_state["ref_geo"])
                            if ok:
                                blink_state["blink_count"] += 1
                                print(f"[INFO] Blink detected! ({blink_state['blink_count']}/{REQUIRED_BLINKS})")
                            else:
                                print(f"[BLINK-REJECT] eyes opened but {why} -> not a blink")
                                blink_state["rejects"] += 1
                        blink_state["consec_low"] = 0
                        blink_state["ref_geo"] = geo
                    elif blink_state["consec_low"] == 0:
                        blink_state["ref_geo"] = geo
                elif blink_state["consec_low"] > 0:
                    # face lost while eyes closed, allow up to 2 frames
                    blink_state["consec_low"] += 1
                    if blink_state["consec_low"] > BLINK_CONSEC_FRAMES + 2:
                        blink_state["consec_low"] = 0

                # collect new anti-spoof scores
                with lock:
                    s, t = fas_result["score"], fas_result["time"]
                if s is not None and t > blink_state["last_fas_time"]:
                    blink_state["fas_scores"].append(s)
                    blink_state["last_fas_time"] = t
                    print(f"[FAS] real score={s:.2f} (need average >= {FAS_THRESHOLD})")

                scores = blink_state["fas_scores"]
                fas_ready = (not fas_nets) or len(scores) >= FAS_MIN_SAMPLES

                if blink_state["blink_count"] >= REQUIRED_BLINKS and fas_ready:
                    blink_state["waiting_blink"] = False
                    recent = scores[-FAS_MIN_SAMPLES:]
                    avg = (sum(recent) / len(recent)) if recent else 1.0
                    if recent and min(recent) < FAS_MIN_EACH:
                        print(f"[FAS] low sample ({min(recent):.2f} < {FAS_MIN_EACH}) -> treat as SPOOF")
                        avg = min(avg, min(recent))
                    if FAS_CALIBRATE:
                        print(f"[CALIBRATE] result: {'REAL' if avg >= FAS_THRESHOLD else 'SPOOF'} (avg {avg:.2f}) - face unlock disabled")
                        last_unlock_time = current_time
                    elif not fas_nets or avg >= FAS_THRESHOLD:
                        if fas_nets:
                            print(f"[FAS] REAL (avg {avg:.2f}) -> unlock")
                        set_banner(f"UNLOCK {blink_state['who']}  real {avg:.2f}", (0, 255, 0))
                        threading.Thread(target=unlock_door, args=("Welcome Home", blink_state["who"], "face"), daemon=True).start()
                    else:
                        print(f"[FAS] SPOOF detected (avg {avg:.2f}) -> door stays locked")
                        # OLED shows a generic message only, details are on the admin stream
                        hold_oled(3.0)
                        oled_show("Access", "Denied")
                        set_banner(f"SPOOF  real {avg:.2f}", (0, 0, 255))
                        buzz("spoof")
                        send_alert("spoof", "Spoof attempt blocked",
                                   "A photo or screen was shown to the camera. Door stayed locked.",
                                   frame)
                        last_unlock_time = current_time   # cooldown before next try
                        threading.Timer(3.0, oled_idle).start()
                elif current_time - blink_state["start_time"] > BLINK_TIMEOUT:
                    if blink_state["blink_count"] >= REQUIRED_BLINKS:
                        print(f"[INFO] Timeout - blink OK but not enough anti-spoof samples ({len(scores)})")
                        set_banner(f"TIMEOUT  samples {len(scores)}/{FAS_MIN_SAMPLES}", (0, 255, 255))
                    else:
                        print("[INFO] Timeout - no blink")
                        set_banner("TIMEOUT  no blink", (0, 255, 255))
                    blink_state["waiting_blink"] = False
                    hold_oled(2.0)
                    oled_show("Try Again", None)
                    threading.Timer(2.0, oled_idle).start()

                # OLED progress bar (blink + samples)
                if blink_state["waiting_blink"]:
                    blinked = blink_state["blink_count"] >= REQUIRED_BLINKS
                    samp = 1.0 if not fas_nets else min(len(scores), FAS_MIN_SAMPLES) / FAS_MIN_SAMPLES
                    secs_left = max(0, int(BLINK_TIMEOUT - (current_time - blink_state["start_time"]) + 0.999))
                    if QUALITY_GUIDE and locations and current_time - last_quality_time >= 0.5:
                        last_quality_time = current_time
                        try:
                            raw_tip, qm = face_quality(frame, locations)
                        except Exception as e:
                            raw_tip, qm = None, f"error {e}"
                        prev_tip = blink_tip
                        blink_tip = stable_tip(raw_tip)
                        if QUALITY_LOG and current_time - last_quality_log >= 2.0:
                            last_quality_log = current_time
                            print(f"[QUALITY-BLINK] {qm} -> {' '.join(raw_tip) if raw_tip else 'OK'} (OLED: {' '.join(blink_tip) if blink_tip else 'Hi'})")
                        if blink_tip != prev_tip:
                            print(f"[QUALITY->OLED] {' '.join(blink_tip) if blink_tip else 'OK (Hi)'}")
                    if blink_tip:
                        line1 = blink_tip[0] if blink_tip[0].startswith("Too") else " ".join(blink_tip)
                    else:
                        line1 = f"Hi {blink_state['who']}!"
                    oled_progress(line1,
                                  "Verifying..." if blinked else f"Blink Eyes {secs_left}s",
                                  (0.5 if blinked else 0.0) + 0.5 * samp)
                else:
                    blink_tip = None

        # ---- draw boxes and names on the stream ----
        with lock:
            fas_s, fas_t = fas_result["score"], fas_result["time"]
        fas_fresh = fas_s is not None and current_time - fas_t < 2.0
        for (top, right, bottom, left), name in zip(locations, names):
            top = int(top * SCALE_Y)
            bottom = int(bottom * SCALE_Y)
            left = int(left * SCALE_X)
            right = int(right * SCALE_X)
            color = (0, 255, 0) if name != "Unknown" else (0, 0, 255)
            label = name
            if name != "Unknown" and fas_fresh:
                label = f"{name}  real {fas_s:.2f}"
                if fas_s < FAS_MIN_EACH:
                    color = (0, 0, 255)          # red
                elif fas_s < FAS_THRESHOLD:
                    color = (0, 165, 255)        # orange
            cv2.rectangle(frame, (left, top), (right, bottom), color, 2)
            cv2.putText(frame, label, (left, max(20, top - 10)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.8, color, 2)

        if blink_state["waiting_blink"]:
            n = len(blink_state["fas_scores"])
            secs_left = max(0, int(BLINK_TIMEOUT - (current_time - blink_state["start_time"]) + 0.999))
            step = "VERIFYING" if blink_state["blink_count"] >= REQUIRED_BLINKS else f"BLINK NOW! {secs_left}s"
            cv2.putText(frame, f"{step}  samples {min(n, FAS_MIN_SAMPLES)}/{FAS_MIN_SAMPLES}", (10, 35),
                        cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 255), 2)
        elif current_time < stream_banner["until"]:
            cv2.putText(frame, stream_banner["text"], (10, 35),
                        cv2.FONT_HERSHEY_SIMPLEX, 1.0, stream_banner["color"], 2)

        # ---- update stream ----
        if current_time - last_stream_time >= stream_interval:
            ret, buf = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), JPEG_QUALITY])
            if ret:
                jpg_bytes = buf.tobytes()
                with output_lock:
                    output_jpg = jpg_bytes
                if USE_RELAY:
                    publish_frame(jpg_bytes)
                clip_add_frame(jpg_bytes, current_time)
                last_stream_time = current_time

        fps_count += 1
        if time.time() - fps_start >= 2:
            last_fps = fps_count / (time.time() - fps_start)
            print(f"Display FPS: {last_fps:.1f}")
            fps_count = 0
            fps_start = time.time()

        if SHOW_WINDOW and current_time - last_window_time >= 1.0 / WINDOW_FPS:
            last_window_time = current_time
            cv2.imshow("Face Recognition", frame)
            if cv2.waitKey(1) & 0xFF == 27:
                break

finally:
    running = False
    worker.join(timeout=1.5)
    keypad_thread.join(timeout=1.5)
    try:
        relay.off()
        relay.close()
    except Exception:
        pass
    try:
        if buzzer is not None:
            buzzer.off()
            buzzer.close()
    except Exception:
        pass
    try:
        oled_show("System", "Stopped")
        exit_button.close()
    except Exception:
        pass
    picam2.stop()
    cv2.destroyAllWindows()
    print("[INFO] Stopped")
