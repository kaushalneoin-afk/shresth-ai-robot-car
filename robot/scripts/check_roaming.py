#!/usr/bin/env python3
import socket
import json
import sys

try:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.connect("/run/user/1000/shresth-status.sock")
    data = b""
    while True:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    sock.close()
    msg = json.loads(data.decode())
    roaming = msg.get("roaming", {})
    print(json.dumps(roaming, indent=2))
except Exception as e:
    print(f"Error: {e}")
    sys.exit(1)