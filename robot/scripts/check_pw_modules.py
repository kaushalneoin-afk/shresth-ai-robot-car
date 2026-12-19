#!/usr/bin/env python3
import subprocess
import sys

result = subprocess.run(["ls", "/usr/lib/aarch64-linux-gnu/pipewire-0.3/"], capture_output=True, text=True)
keywords = ["echo", "aec", "noise", "rnnoise", "vad", "webrtc"]
for line in result.stdout.split("\n"):
    if any(k in line.lower() for k in ["echo", "aec", "noise", "rnnoise", "vad", "webrtc"]):
        print(line)