#!/usr/bin/env python3
"""Run face enrollment on Raspberry Pi: stop service, capture new face frames, restart service."""
import os
import sys
import time
import paramiko

PI_HOST = os.environ.get("PI_SSH_HOST", "krptech.local")
PI_USER = os.environ.get("PI_SSH_USER", "krptech")
PI_PASS = os.environ.get("PI_SSH_PASS", "dart")
PI_PORT = int(os.environ.get("PI_SSH_PORT", "22"))

def run():
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    print(f"Connecting to {PI_USER}@{PI_HOST}...")
    client.connect(PI_HOST, PI_PORT, PI_USER, PI_PASS, timeout=10)

    # 0. Upload models.py
    print("Uploading updated models.py...")
    sftp = client.open_sftp()
    local_models = os.path.join(os.path.dirname(__file__), "app", "config", "models.py")
    sftp.put(local_models, "/home/krptech/piebot/app/config/models.py")
    sftp.close()

    # 1. Stop service so it releases /dev/video0 (the upper camera)
    print("Stopping shresth-robot service to free camera...")
    stdin, stdout, stderr = client.exec_command(f"echo '{PI_PASS}' | sudo -S systemctl stop shresth-robot.service")
    stdout.channel.recv_exit_status()
    time.sleep(2)

    # 2. Run enrol_faces.py
    print("Running face enrollment for Kaushal (capturing up to 6 frames)...")
    cmd = (
        "cd /home/krptech/piebot && "
        "PYTHONPATH=/home/krptech/piebot /usr/bin/python3 scripts/enrol_faces.py --name Kaushal --frames 6 --looks 40"
    )
    stdin, stdout, stderr = client.exec_command(cmd)
    exit_code = stdout.channel.recv_exit_status()
    out = stdout.read().decode()
    err = stderr.read().decode()
    print("Enrollment exit code:", exit_code)
    print("Enrollment output:\n", out)
    if err:
        print("Enrollment stderr:\n", err)

    # 3. Restart service
    print("Restarting shresth-robot service...")
    stdin, stdout, stderr = client.exec_command(f"echo '{PI_PASS}' | sudo -S systemctl restart shresth-robot.service")
    stdout.channel.recv_exit_status()
    time.sleep(4)

    # 4. Check status and journal
    stdin, stdout, stderr = client.exec_command("systemctl is-active shresth-robot.service")
    print("Service active:", stdout.read().decode().strip())

    stdin, stdout, stderr = client.exec_command("journalctl -u shresth-robot.service -n 25 --no-pager")
    print("Recent logs:\n", stdout.read().decode())

    client.close()

if __name__ == "__main__":
    run()
