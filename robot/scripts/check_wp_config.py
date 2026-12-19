#!/usr/bin/env python3
import subprocess
import sys

result = subprocess.run(["cat", "/usr/share/wireplumber/wireplumber.conf"], capture_output=True, text=True)
keywords = ["echo", "aec", "noise", "vad", "rnnoise", "webrtc", "cancel"]
for line in result.stdout.split("\n"):
    if any(k in line.lower() for k in keywords):
        print(line)