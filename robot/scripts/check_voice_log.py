import os
import subprocess

env = dict(os.environ, PI_SSH_HOST=os.environ.get("PI_SSH_HOST", "shresth-pi.local"))
script = """
import subprocess
out = subprocess.check_output(['journalctl', '-u', 'shresth-robot.service', '-n', '2000', '--no-pager'], text=True, errors='replace')
for line in out.splitlines():
    if 'voice heard:' in line:
        print(line)
"""
res = subprocess.run(["python", "robot/scripts/sshpi.py", f"python3 -c {subprocess.list2cmdline([script])}"], env=env, capture_output=True, text=True)
for line in res.stdout.splitlines():
    print(line)
