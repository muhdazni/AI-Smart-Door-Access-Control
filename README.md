# DoorWatch – Smart Door Lock with Face Recognition

Face recognition door lock running on a Raspberry Pi 4, with anti-spoofing,
PIN keypad, exit button and Home Assistant alerts.

![Schematic](docs/doorwatch_schematic.png)

## Features

- Face recognition (dlib / `face_recognition`) on the Pi, no cloud
- Anti-spoofing: blink detection + 2 MiniFASNet models, rejects photos and phone screens
- USB numeric keypad PIN with 3-try lockout
- Exit button for opening from inside
- 0.96" OLED with prompts (Scan Face, Blink Eyes, Wrong PIN, ...)
- Buzzer for wrong PIN, unknown face and spoof attempts
- Home Assistant: phone notification with photo, 15 s event video clip, unlock log,
  Pi health report (CPU temp, power, FPS)
- Camera watchdog and systemd auto-start

## How it works

![Flowchart](docs/doorwatch_flowchart.png)

## Hardware

| Part | Connection |
|---|---|
| Raspberry Pi 4 (4GB) | 5V 3A USB-C |
| Raspberry Pi Camera | CSI |
| 5V relay module | IN → GPIO18 (pin 12), active HIGH |
| 12V solenoid lock | via relay COM/NO, 1N4001 flyback diode |
| Exit push button | GPIO17 (pin 11) ↔ GND |
| Active piezo buzzer | GPIO27 (pin 13), GND (pin 14) |
| OLED SSD1306 128x64 | I2C SDA GPIO2, SCL GPIO3, 3.3V |
| USB numeric keypad | USB |
| 12V adapter + buck converter | 12V for solenoid, 5V for relay |

## Files

| File | Description |
|---|---|
| `door_system.py` | Main program (camera, recognition, anti-spoof, relay, keypad, OLED, alerts) |
| `stream_relay.py` | Serves the camera stream and clips to Home Assistant (port 8080) |
| `capture_faces.py` | Take face photos into `dataset/<name>/` |
| `encode_faces.py` | Build `encodings.pickle` from the dataset |
| `test_relay.py` | Relay test |
| `start_door.sh` / `watch_door.sh` | Start/stop/status and live log |
| `systemd/` | Service files for auto-start |
| `anti_spoof_models/` | MiniFASNet models converted to ONNX |

## Setup

```bash
sudo apt install python3-picamera2 pigpio ffmpeg
sudo systemctl enable --now pigpiod
python3 -m venv --system-site-packages ~/face-env
~/face-env/bin/pip install face_recognition opencv-python flask luma.oled gpiozero

# 1. take photos and build encodings
python3 capture_faces.py        # set PERSON first
~/face-env/bin/python3 encode_faces.py

# 2. set your PIN in door_system.py (PASSWORD)
# 3. optional: copy ha_alert.conf.example to ha_alert.conf and fill in your webhook URLs
chmod 600 ha_alert.conf

# 4. install services
sudo cp systemd/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now door-relay.service door.service
```

Stream: `http://<PI_IP>:8080/video`

## Credits

- [face_recognition](https://github.com/ageitgey/face_recognition) / dlib
- [Silent-Face-Anti-Spoofing](https://github.com/minivision-ai/Silent-Face-Anti-Spoofing) (MiniFASNet models, Apache-2.0)
