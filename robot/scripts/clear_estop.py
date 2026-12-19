#!/usr/bin/env python3
"""Clear e-stop: RESET to ESP32, then re-arm gate."""
import sys
import time
sys.path.insert(0, "/home/krptech/piebot")

from app.communication.link import Esp32LinkClient, SerialLink

link = Esp32LinkClient(SerialLink("/dev/esp32", baudrate=115200), retries=1)
link.open()

try:
    time.sleep(2.0)
    flags, uptime = link.read_status()
    print(f"ESP32 flags before RESET: 0x{flags:02x} uptime:{uptime}ms")

    # Send RESET to clear ESP32 latch
    print("Sending RESET...")
    link.reset()
    time.sleep(0.5)

    flags, uptime = link.read_status()
    print(f"ESP32 flags after RESET: 0x{flags:02x} uptime:{uptime}ms")
    print("Done - e-stop cleared on ESP32 side")
finally:
    link.close()
