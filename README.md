<p align="center">
  <img src="docs/banner.svg" alt="AI Smart Door Access Control" width="100%">
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Raspberry%20Pi-4B-C51A4A?logo=raspberrypi&logoColor=white" alt="Raspberry Pi 4">
  <img src="https://img.shields.io/badge/Python-3-3776AB?logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/OpenCV-DNN-5C3EE8?logo=opencv&logoColor=white" alt="OpenCV">
  <img src="https://img.shields.io/badge/dlib-face__recognition-0b7285" alt="dlib">
  <img src="https://img.shields.io/badge/Home%20Assistant-alerts-18BCF2?logo=homeassistant&logoColor=white" alt="Home Assistant">
  <img src="https://img.shields.io/badge/ESP32-ESPHome-E7352C?logo=espressif&logoColor=white" alt="ESP32">
</p>

<p align="center">
  <b>Face recognition door lock that runs fully on a Raspberry Pi 4.</b><br>
  Blocks photo and phone-screen attacks, supports PIN and exit button,<br>
  and sends phone alerts with photos and video clips through Home Assistant.
</p>

---

## ✨ Features

| | Feature | Details |
|---|---|---|
| 🙂 | **Face recognition** | dlib 128-D face embeddings, runs locally (no cloud) |
| 🛡️ | **Anti-spoofing** | Blink check with face-geometry test + 2 MiniFASNet models, rejects photos and screens |
| 🔢 | **PIN keypad** | USB numeric keypad, 3 wrong tries → 30 s lockout |
| 🚪 | **Exit button** | Open the door from inside |
| 📟 | **OLED display** | Scan Face · Blink Eyes · Wrong PIN · Locked countdown · lighting hints |
| 🔔 | **Buzzer** | Different patterns for wrong PIN, unknown face and spoof attempt |
| 📱 | **Phone alerts** | Home Assistant notification with snapshot + 15 s event video clip |
| 📊 | **Health report** | CPU temperature, power status and FPS sent to Home Assistant every minute |
| ♻️ | **Reliable** | Camera watchdog, systemd auto-start, solenoid always locks on error |

## 🔄 How it works

<p align="center">
  <img src="docs/flowchart.png" alt="Flowchart" width="85%">
</p>

## 🧩 System overview

```mermaid
flowchart LR
    CAM[Pi Camera] --> PI[Raspberry Pi 4<br/>door_system.py]
    KEY[USB Keypad] --> PI
    BTN[Exit Button] --> PI
    PI --> RLY[Relay] --> LOCK[12V Solenoid Lock]
    PI --> OLED[OLED]
    PI --> BUZ[Buzzer]
    PI -- stream / webhooks --> HA[Home Assistant<br/>Raspberry Pi 5]
    ESP[ESP32<br/>DHT22 + PIR] --> HA
    HA --> PHONE[📱 Phone alerts]
    HA --> DASH[Dashboard]
```

## 🔌 Hardware & wiring

<p align="center">
  <img src="docs/schematic.png" alt="Schematic" width="100%">
</p>

| Part | Connection |
|---|---|
| Raspberry Pi 4 (4GB) | 5V 3A USB-C |
| Raspberry Pi Camera | CSI |
| 5V relay module | IN → GPIO18 (pin 12), active HIGH |
| 12V solenoid lock | relay COM/NO, 1N4001 flyback diode |
| Exit push button | GPIO17 (pin 11) ↔ GND |
| Active piezo buzzer | GPIO27 (pin 13), GND (pin 14) |
| OLED SSD1306 128×64 | I2C: SDA GPIO2, SCL GPIO3, 3.3V |
| USB numeric keypad | USB |
| 12V adapter + buck converter | 12V solenoid, 5V relay / ESP32 |

## 📁 Project structure

```
AI-Smart-Door-Access-Control/
├── door_system.py          # main program
├── stream_relay.py         # camera stream + clips for Home Assistant (port 8080)
├── capture_faces.py        # take face photos into dataset/<name>/
├── encode_faces.py         # build encodings.pickle
├── test_relay.py           # relay test
├── start_door.sh           # start / stop / status / log
├── watch_door.sh           # live log
├── ha_alert.conf.example   # Home Assistant webhook config template
├── anti_spoof_models/      # MiniFASNet ONNX models
├── systemd/                # auto-start services
└── docs/                   # schematic, flowchart, banner
```

## 🚀 Setup

<details>
<summary><b>Click to expand</b></summary>

```bash
# packages
sudo apt install python3-picamera2 pigpio ffmpeg
sudo systemctl enable --now pigpiod
python3 -m venv --system-site-packages ~/face-env
~/face-env/bin/pip install face_recognition opencv-python flask luma.oled gpiozero

# 1. register faces
python3 capture_faces.py               # set PERSON at the top first
~/face-env/bin/python3 encode_faces.py

# 2. set your PIN in door_system.py (PASSWORD)

# 3. optional Home Assistant alerts
cp ha_alert.conf.example ha_alert.conf && chmod 600 ha_alert.conf

# 4. auto-start
sudo cp systemd/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now door-relay.service door.service
```

Live stream: `http://<PI_IP>:8080/video`

</details>

## 🔐 Privacy

Face photos (`dataset/`), face encodings (`encodings.pickle`) and webhook secrets
(`ha_alert.conf`) are **not** included in this repository.

## 🙏 Credits

- [face_recognition](https://github.com/ageitgey/face_recognition) / [dlib](http://dlib.net/)
- [Silent-Face-Anti-Spoofing](https://github.com/minivision-ai/Silent-Face-Anti-Spoofing) – MiniFASNet models (Apache-2.0)
- [Home Assistant](https://www.home-assistant.io/)
