import getpass
import os
import paramiko

host = os.environ.get("PI_SSH_HOST", "shresth-pi.local")
user = os.environ.get("PI_SSH_USER", "pi")
password = os.environ.get("PI_SSH_PASS") or getpass.getpass(f"Password for {user}@{host}: ")

client = paramiko.SSHClient()
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
client.connect(hostname=host, port=22, username=user, password=password, timeout=60, banner_timeout=30, auth_timeout=60, look_for_keys=False, allow_agent=False)

print("=" * 60)
print("VOICE COMMAND TEST ON PI")
print("=" * 60)

# Check voice config
print("\n--- Voice Config ---")
stdin, stdout, stderr = client.exec_command("grep -A 10 '^voice:' /home/krptech/piebot/configs/robot.default.yaml")
print(stdout.read().decode())

# Test voice command parsing
print("\n--- Voice Parsing Test ---")
stdin, stdout, stderr = client.exec_command(
    'cd /home/krptech/piebot/release_v241/robot && '
    '/home/krptech/piebot/venv/bin/python -c '
    '"from app.voice import CommandParser; p=CommandParser(); [print(t + chr(32) + \" -> \" + p.parse(t).kind.value) for t in [\"shresth forward\",\"shresth reverse\",\"shresth turn left\",\"shresth turn right\",\"shresth stop\",\"shresth drive\"]]"'
)
print(stdout.read().decode())
if stderr.read().decode():
    print("STDERR:", stderr.read().decode())

# Check recent voice logs
print("\n--- Recent Voice Logs ---")
stdin, stdout, stderr = client.exec_command(
    'sudo journalctl -u shresth-robot -n 30 --no-pager 2>&1 | grep -iE "voice|sense|speak|reply|gate|sonar|obstacle"'
)
print(stdout.read().decode())

client.close()
print("\nDone.")