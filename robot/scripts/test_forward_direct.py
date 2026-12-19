#!/usr/bin/env python3
"""Direct forward test through MotorService -> SafetyGate -> ESP32.
Feeds ESP32 heartbeat watchdog during test."""
import sys
import time
import threading
sys.path.insert(0, "/home/krptech/piebot")

from app.communication.link import Esp32LinkClient, SerialLink
from app.safety.controller import DeterministicMotionController
from app.safety.gate import SafetyGate
from app.safety.service import MotorService
from app.safety.models import LinearAngular, SafetyContext
from app.config.loader import load_robot_config

stop_hb = False

def hb_loop(link):
    while not stop_hb:
        try:
            link.heartbeat()
        except Exception:
            pass
        time.sleep(0.3)

def main():
    global stop_hb
    config = load_robot_config("/home/krptech/piebot/configs/robot.default.yaml")

    serial = SerialLink("/dev/esp32", baudrate=115200)
    link = Esp32LinkClient(serial, retries=1)
    link.open()

    try:
        print("Waiting for ESP32...")
        time.sleep(2.0)

        # Feed watchdog
        hb_thread = threading.Thread(target=hb_loop, args=(link,), daemon=True)
        hb_thread.start()
        time.sleep(0.5)

        flags, uptime = link.read_status()
        print(f"ESP32 flags: 0x{flags:02x} uptime:{uptime}ms")

        gate = SafetyGate(config)
        gate.arm()

        controller = DeterministicMotionController(config.motion, config.calibration)
        service = MotorService(controller, gate, link)

        ctx = SafetyContext(
            heartbeat_ok=True, battery_ok=True, motion_required=True,
            front_clearance_cm=50.0, rear_clearance_cm=50.0,
        )

        print("\n=== FORWARD: linear=0.2, angular=0.0 (both sides same duty) ===")
        decision = service.request(LinearAngular(0.2, 0.0), ctx, dt=0.5)
        print(f"Gate: approved={decision.approved} reason={decision.reason}")
        if decision.approved:
            print("Motors FORWARD for 3 seconds...")
            time.sleep(3.0)
            print("3s done")
        else:
            print("REFUSED - not moving")

        print("\n=== BRAKE ===")
        service.stop()
        print("Stopped.")
    finally:
        stop_hb = True
        hb_thread.join(timeout=1.0)
        link.close()

if __name__ == "__main__":
    main()
