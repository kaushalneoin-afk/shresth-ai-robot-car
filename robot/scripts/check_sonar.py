#!/usr/bin/env python3
import socket
import json

try:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    s.connect("/run/user/1000/shresth-status.sock")
    s.send(b'{"protocol":1}\r\n')
    data = b""
    while True:
        try:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
        except socket.timeout:
            break
    s.close()
    print(data.decode())
except Exception as e:
    print(f"Error: {e}")
