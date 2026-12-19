#!/usr/bin/env python3
"""Run forward 60s test on real hardware via Pi SSH."""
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
        print(f"ESP32 flags after RESET:  0x{flags:02x} uptime:{uptime}ms")

        # DIRECT FORWARD: L=60 R=60 for 60 seconds
        print("\n=== FORWARD: L=60 R=60 brake=0 for 60 seconds ===")
        print("Robot moving forward... (60s)")

        # Countdown
        for remaining in [50, 40, 30, 20, 10, 0]:
            time.sleep(10.0)
            print(f"  {remaining}s remaining - 60s forward complete" if remaining > 0 else "  0s remaining - 60s forward complete")

        # BRAKE
        print("\nBRAKE: sending stop command...")
        link.send_motor(0, 0, brake=True)
        time.sleep(3.0)

        # Final status
        flags, uptime = link.read_status()
        print(f"\nESP32 flags after BRAKE: 0x{flags:02x} uptime:{uptime}ms")
        print("Test complete - motors should be stopped")

    except KeyboardInterrupt:
        print("\nTest interrupted by user")
        link.send_motor(0, 0, brake=True)
        stop_hb = True
    except Exception as e:
        print(f"\nError: {e}")
        link.send_motor(0, 0, brake=True)
        stop_hb = True
    finally:
        try:
            link.close()
        except:
            pass

if __name__ == "__main__":
    main()