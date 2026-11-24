#!/usr/bin/env python3
"""Read a single snapshot from /run/user/1000/shresth-status.sock and format it."""
import json
import socket
import sys

def main():
    sock_path = "/run/user/1000/shresth-status.sock"
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(2.0)
        s.connect(sock_path)
        data = b""
        while b"\n" not in data:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
        s.close()
        line = data.decode("utf-8", errors="replace").split("\n")[0].strip()
        if not line:
            print("No data received from status socket")
            return 1
        parsed = json.loads(line)
        print(json.dumps(parsed, indent=2))
        return 0
    except Exception as e:
        print(f"Error reading status socket: {e}", file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(main())
