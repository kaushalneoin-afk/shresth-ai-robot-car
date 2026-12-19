import os
import subprocess

env = dict(os.environ, PI_SSH_HOST=os.environ.get("PI_SSH_HOST", "shresth-pi.local"))
script = """
python3 -c "
import subprocess, array, math
cmd = ['arecord', '-q', '-D', 'plughw:4,0', '-t', 'raw', '-f', 'S16_LE', '-r', '16000', '-c', '1', '-d', '2']
proc = subprocess.run(cmd, capture_output=True)
pcm = proc.stdout
samples = array.array('h')
samples.frombytes(pcm)
rms = math.sqrt(sum(v*v for v in samples)/len(samples)) if samples else 0
print('2-second ambient capture RMS:', round(rms, 2), 'Total samples:', len(samples))
"
"""
res = subprocess.run(["python", "robot/scripts/sshpi.py", script.strip()], env=env, capture_output=True, text=True)
print(res.stdout)
print(res.stderr)
