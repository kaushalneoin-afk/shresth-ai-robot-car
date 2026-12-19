import subprocess
result = subprocess.run(["pactl", "list", "modules"], capture_output=True, text=True)
keywords = ["echo-cancel", "rnnoise", "vad", "ladspa", "webrtc", "echo", "robot"]
for line in result.stdout.split("\n"):
    if any(k in line.lower() for k in ["echo-cancel", "rnnoise", "vad", "ladspa", "webrtc", "echo", "robot"]):
        print(line)