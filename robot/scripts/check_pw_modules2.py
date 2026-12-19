#!/usr/bin/env python3
import subprocess
import sys

result = subprocess.run(["/usr/bin/pw-cli", "list-objects"], capture_output=True, text=True)
keywords = ["echo", "aec", "noise", "rnnoise", "vad", "webrtc", "cancel"]
for line in result.stdout.split("\n"):
    if any(k in line.lower() for k in ["echo", "aec", "noise", "rnnoise", "vad", "webrtc", "cancel"]):
        print(line)