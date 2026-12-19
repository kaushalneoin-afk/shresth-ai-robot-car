#!/usr/bin/env python3
"""Test forward motion through MotorService -> SafetyGate -> ESP32.
Keeps ESP32 heartbeat watchdog fed during the test."""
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
from app.config.models import RobotConfig

stop_heartbeat = False

def heartbeat_loop(link, interval_s=0.3):
    """Feed the ESP32 watchdog so it doesn't expire during the test."""
    while not stop_heartbeat:
        try:
            link.heartbeat()
        except Exception:
            pass
        time.sleep(interval_s)

def main():
    global stop_heartbeat
    config: RobotConfig = load_robot_config("/home/krptech/piebot/configs/robot.default.yaml")

    serial = SerialLink("/dev/esp32", baudrate=115200)
    link = Esp32LinkClient(serial, retries=1)
    link.open()

    try:
        print("Waiting for ESP32 to be ready...")
        time.sleep(2.0)

        # Start heartbeat loop to keep watchdog fed
        hb_thread = threading.Thread(target=heartbeat_loop, args=(link,), daemon=True)
        hb_thread.start()

        # Wait a moment for first heartbeat
        time.sleep(0.5)

        # Check ESP32 status
        try:
            flags, uptime = link.read_status()
            print(f"ESP32 status flags: 0x{flags:02x}, uptime: {uptime}ms")
        except Exception as e:
            print(f"Could not read ESP32 status: {e}")

        # Send RESET to clear any latched state
        print("\n--- Sending RESET to clear ESP32 latches ---")
        link.reset()
        time.sleep(0.5)
        try:
            flags, uptime = link.read_status()
            print(f"ESP32 status after RESET: 0x{flags:02x}, uptime: {uptime}ms")
        except Exception as e:
            print(f"Could not read ESP32 status: {e}")

        gate = SafetyGate(config)
        gate.arm()

        controller = DeterministicMotionController(config.motion, config.calibration)
        service = MotorService(controller, gate, link)

        ctx = SafetyContext(
            heartbeat_ok=True,
            battery_ok=True,
            motion_required=True,
            front_clearance_cm=50.0,
            rear_clearance_cm=50.0,
        )

        print("\n--- Sending FORWARD (linear=0.2 m/s, both sides) ---")
        target = LinearAngular(linear_mps=0.2, angular_rps=0.0)
        decision = service.request(target, ctx, dt=0.5)
        print(f"Gate decision: approved={decision.approved} reason={decision.reason}")
        if decision.approved:
            print("Motors commanded FORWARD - holding for 3 seconds...")
            time.sleep(3.0)
            print("3 seconds elapsed - robot should be moving forward")
        else:
            print("FORWARD was REFUSED by safety gate - not moving")

        print("\n--- Sending BRAKE ---")
        service.stop()
        print("Done. Motors stopped.")
    finally:
        stop_heartbeat = True
        hb_thread.join(timeout=1.0)
        link.close()

if __name__ == "__main__":
    main()
