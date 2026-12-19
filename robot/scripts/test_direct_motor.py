#!/usr/bin/env python3
"""Direct ESP32 motor test via link layer only - bypasses MotorService/SafetyGate.
Sends MOTOR frames directly: left and right duty, both positive = forward."""
import sys
import time
import threading
sys.path.insert(0, "/home/krptech/piebot")

from app.communication.link import Esp32LinkClient, SerialLink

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
    link = Esp32LinkClient(SerialLink("/dev/esp32", baudrate=115200), retries=1)
    link.open()

    try:
        print("Waiting for ESP32...")
        time.sleep(2.0)

        hb_thread = threading.Thread(target=hb_loop, args=(link,), daemon=True)
        hb_thread.start()
        time.sleep(0.5)

        flags, uptime = link.read_status()
        print(f"ESP32 flags: 0x{flags:02x} uptime:{uptime}ms")

        # Try FORWARD: L=60 R=60 - needs ALL 3 front sonars valid (front_right unproven -> blocked)
        print("\n=== DIRECT MOTOR: L=60 R=60 brake=0 (FORWARD) ===")
        try:
            link.send_motor(60, 60, brake=False)
            print("Sent: L=60 R=60 brake=0 -> ACK received (forward)")
            time.sleep(3.0)
            print("3s forward done")
        except Exception as e:
            print(f"NACKED: {e} (front_right sonar never echoes -> SONAR_FAULT blocks FORWARD)")

        # Brake
        print("\n=== BRAKE: L=0 R=0 brake=1 ===")
        link.send_motor(0, 0, brake=True)
        print("Sent brake -> ACK received")
        time.sleep(1.0)

        print("\nDone.")
    finally:
        stop_hb = True
        hb_thread.join(timeout=1.0)
        link.close()

if __name__ == "__main__":
    main()
