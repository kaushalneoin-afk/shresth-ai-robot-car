#!/usr/bin/env python3
"""Direct forward test: RESET clears latches, then L=60 R=60 FORWARD for 60s."""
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

        # Clear any latched faults
        print("Sending RESET...")
        link.reset()
        time.sleep(0.5)

        flags, uptime = link.read_status()
        print(f"ESP32 flags after RESET: 0x{flags:02x} uptime:{uptime}ms")

        # DIRECT FORWARD: L=60 R=60 for 60 seconds
        print("\n=== FORWARD: L=60 R=60 brake=0 for 60 seconds ===")
        link.send_motor(60, 60, brake=False)
        print("Sent: L=60 R=60 brake=0 -> ACK received")
        print("Robot moving forward... (60s)")

        # Count down in 10s increments
        for remaining in (50, 40, 30, 20, 10):
            time.sleep(10)
            print(f"  {remaining}s remaining")

        print("  0s remaining - 60s forward complete")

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
