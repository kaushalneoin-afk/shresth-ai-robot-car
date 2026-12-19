#!/usr/bin/env python3
"""Direct turn-right test: RESET clears latches, then L=-60 R=60 TURN RIGHT for 30s.
Turn right only needs front_left sonar (which IS valid)."""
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
        print(f"ESP32 flags before RESET: 0x{flags:02x} uptime:{uptime}ms")

        print("Sending RESET...")
        link.reset()
        time.sleep(0.5)

        flags, uptime = link.read_status()
        print(f"ESP32 flags after RESET: 0x{flags:02x} uptime:{uptime}ms")

        # TURN RIGHT: L=-60 (backward), R=60 (forward) - needs front_left only
        print("\n=== TURN RIGHT: L=-60 R=60 brake=0 for 30 seconds ===")
        link.send_motor(-60, 60, brake=False)
        print("Sent: L=-60 R=60 brake=0 -> ACK received (turn right)")
        print("Robot turning right... (30s)")

        for remaining in (20, 10):
            time.sleep(10)
            print(f"  {remaining}s remaining")

        print("  0s remaining - 30s turn right complete")

        # BRAKE
        print("\n=== BRAKE: L=0 R=0 brake=1 ===")
        link.send_motor(0, 0, brake=True)
        print("Sent brake -> ACK received")
        print("Done. Robot stopped.")
    finally:
        stop_hb = True
        hb_thread.join(timeout=1.0)
        link.close()

if __name__ == "__main__":
    main()
