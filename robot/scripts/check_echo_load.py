#!/usr/bin/env python3
import subprocess
import sys

result = subprocess.run(["journalctl", "-u", "shresth-robot", "-n", "200", "--no-pager"], capture_output=True, text=True)
keywords = ["echo-cancel", "echo-cancel", "load-echo", "load.*echo", "module.*echo", "echo-cancel"]
for line in result.stdout.split("\n"):
    if any(k in line.lower() for k in keywords):
        print(line)