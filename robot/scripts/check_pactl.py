import subprocess
out = subprocess.run(["pactl", "list", "modules"], capture_output=True, text=True).stdout
keywords = ["echo-cancel", "rnnoise", "vad", "ladspa", "webrtc", "echo", "robot"]
for line in out.split("\n"):
    if any(k in line.lower() for k in keywords):
        print(line)