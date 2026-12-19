#!/usr/bin/env python3
"""Deploy vision update (1000+ basic objects & lower camera support) to Raspberry Pi."""
import os
import sys
import tarfile
import tempfile
from pathlib import Path
import paramiko

PI_HOST = os.environ.get("PI_SSH_HOST", "krptech.local")
PI_USER = os.environ.get("PI_SSH_USER", "krptech")
PI_PASS = os.environ.get("PI_SSH_PASS", "dart")
PI_PORT = int(os.environ.get("PI_SSH_PORT", "22"))

PROJECT_DIR = Path(__file__).resolve().parent.parent
ROBOT_DIR = PROJECT_DIR / "robot"

FILES_TO_DEPLOY = [
    ("app/perception/vision/faces.py", "app/perception/vision/faces.py"),
    ("app/perception/vision/patrol.py", "app/perception/vision/patrol.py"),
    ("app/perception/vision/basic_objects.py", "app/perception/vision/basic_objects.py"),
    ("app/perception/vision/awareness.py", "app/perception/vision/awareness.py"),
    ("app/perception/vision/tiers.py", "app/perception/vision/tiers.py"),
    ("app/perception/vision/goal.py", "app/perception/vision/goal.py"),
    ("app/ai/agent.py", "app/ai/agent.py"),
    ("app/ai/intent.py", "app/ai/intent.py"),
    ("app/config/models.py", "app/config/models.py"),
    ("app/main.py", "app/main.py"),
    ("configs/hardware.yaml", "configs/hardware.yaml"),
    ("configs/robot.default.yaml", "configs/robot.default.yaml"),
    ("tests/test_faces.py", "tests/test_faces.py"),
    ("tests/test_patrol.py", "tests/test_patrol.py"),
    ("tests/test_vision_basic_objects.py", "tests/test_vision_basic_objects.py"),
]


def create_archive() -> Path:
    tar_path = Path(tempfile.gettempdir()) / "piebot_vision_update.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tar:
        for local_rel, arc_rel in FILES_TO_DEPLOY:
            local_full = ROBOT_DIR / local_rel
            if not local_full.exists():
                print(f"Warning: {local_full} does not exist!")
                continue
            tar.add(str(local_full), arcname=arc_rel)
    print(f"Created archive: {tar_path} ({tar_path.stat().st_size} bytes)")
    return tar_path


def deploy():
    tar_path = create_archive()
    print(f"Connecting to {PI_USER}@{PI_HOST}:{PI_PORT}...")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(
            hostname=PI_HOST,
            port=PI_PORT,
            username=PI_USER,
            password=PI_PASS,
            timeout=10,
            look_for_keys=False,
            allow_agent=False,
        )
    except Exception as exc:
        print(f"Failed to connect to Pi at {PI_HOST}: {exc}")
        return 1

    sftp = client.open_sftp()
    remote_tar = "/tmp/piebot_vision_update.tar.gz"
    print(f"Uploading archive to {remote_tar}...")
    sftp.put(str(tar_path), remote_tar)
    sftp.close()

    print("Extracting archive into /home/krptech/piebot/ ...")
    extract_cmd = "tar -xzf /tmp/piebot_vision_update.tar.gz -C /home/krptech/piebot/"
    stdin, stdout, stderr = client.exec_command(extract_cmd)
    exit_code = stdout.channel.recv_exit_status()
    if exit_code != 0:
        print(f"Extract failed: {stderr.read().decode()}")
        client.close()
        return exit_code

    print("Running pytest on Pi to verify installation...")
    test_cmd = (
        "cd /home/krptech/piebot && "
        "/home/krptech/piebot/venv/bin/pytest tests/test_faces.py tests/test_patrol.py tests/test_vision_basic_objects.py -q"
    )
    stdin, stdout, stderr = client.exec_command(test_cmd)
    print(stdout.read().decode())
    print(stderr.read().decode())

    print("Restarting shresth-robot.service...")
    restart_cmd = f"echo '{PI_PASS}' | sudo -S systemctl restart shresth-robot.service"
    stdin, stdout, stderr = client.exec_command(restart_cmd)
    exit_code = stdout.channel.recv_exit_status()
    print("Service restarted with exit code:", exit_code)

    import time
    time.sleep(3)

    status_cmd = "systemctl is-active shresth-robot.service"
    stdin, stdout, stderr = client.exec_command(status_cmd)
    print("Service status:", stdout.read().decode().strip())

    log_cmd = "journalctl -u shresth-robot.service -n 25 --no-pager"
    stdin, stdout, stderr = client.exec_command(log_cmd)
    print("Recent logs:\n", stdout.read().decode())

    client.close()
    print("Deployment completed successfully!")
    return 0


if __name__ == "__main__":
    sys.exit(deploy())
