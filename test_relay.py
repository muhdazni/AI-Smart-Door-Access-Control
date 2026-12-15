"""Relay test on GPIO18: check if the solenoid clicks on HIGH or LOW."""
from gpiozero import DigitalOutputDevice
from gpiozero.pins.pigpio import PiGPIOFactory
from time import sleep

pin = DigitalOutputDevice(18, active_high=True, initial_value=True, pin_factory=PiGPIOFactory())
try:
    for i in range(1):
        pin.on()
        print(f"[{i+1}/1] Pin HIGH (3.3V) for 5 seconds ...", flush=True)
        sleep(5)
        pin.off()
        print(f"[{i+1}/1] Pin LOW (0V) for 5 seconds ...", flush=True)
        sleep(5)
finally:
    pin.on()
    print("Done. Pin left HIGH.", flush=True)
