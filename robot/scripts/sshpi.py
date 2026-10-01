"""Non-interactive SSH executor for the Raspberry Pi robot.

Runs a command over SSH using paramiko and prints combined output.
Designed for inspection and deployment from the Windows dev host.

Usage:
    python scripts/sshpi.py "hostname && uname -a"
    PI_SSH_HOST=10.61.7.245 PI_SSH_USER=krptech python scripts/sshpi.py <cmd>

Uses plumbed credentials from PI_SSH_HOST / PI_SSH_USER / PI_SSH_PASS env vars
or sensible defaults. Overrides use a local, gitignored credentials file if
present (see scripts/README). No credentials are hardcoded in the repo.
"""

from __future__ import annotations

import getpass
import os
import sys

import paramiko


def _resolve(env_name: str, default: str = "") -> str:
    return os.environ.get(env_name, default)


def build_client() -> paramiko.SSHClient:
    host = _resolve("PI_SSH_HOST", "10.172.42.245")
    user = _resolve("PI_SSH_USER", "krptech")
    password = _resolve("PI_SSH_PASS")
    port = int(_resolve("PI_SSH_PORT", "22"))
    banner_timeout = int(_resolve("PI_SSH_BANNER_TIMEOUT", "40"))

    if not password:
        password = getpass.getpass(f"Password for {user}@{host}: ")

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        hostname=host,
        port=port,
        username=user,
        password=password,
        timeout=15,
        banner_timeout=banner_timeout,
        auth_timeout=15,
        look_for_keys=False,
        allow_agent=False,
    )
    return client


def run_command(command: str, timeout: int = 120, sudo: bool = False) -> tuple[int, str]:
    client = build_client()
    try:
        if sudo:
            password = os.environ.get("PI_SSH_PASS", "")
            sudo_prefix = f"echo {shell_quote(password)} | sudo -S bash -c "
            command = sudo_prefix + shell_quote(command)
        stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
        out = stdout.read().decode("utf-8", errors="replace")
        err = stderr.read().decode("utf-8", errors="replace")
        status = stdout.channel.recv_exit_status()
    finally:
        client.close()
    text = out
    if err and status != 0:
        text += "\n[stderr] " + err
    return status, text


def shell_quote(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def upload_file(local_path: str, remote_path: str) -> None:
    client = build_client()
    try:
        sftp = client.open_sftp()
        sftp.put(local_path, remote_path)
        sftp.close()
    finally:
        client.close()


def download_file(remote_path: str, local_path: str) -> None:
    client = build_client()
    try:
        sftp = client.open_sftp()
        sftp.get(remote_path, local_path)
        sftp.close()
    finally:
        client.close()


if __name__ == "__main__":
    try:
        import argparse
        import time

        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--upload", nargs=2, metavar=("LOCAL", "REMOTE"))
        parser.add_argument("--download", nargs=2, metavar=("REMOTE", "LOCAL"))
        parser.add_argument("--timeout", type=int, default=120)
        parser.add_argument(
            "--retry",
            type=int,
            default=0,
            help="retry the whole operation this many times on SSH errors",
        )
        parser.add_argument(
            "--sudo",
            action="store_true",
            help="run command via sudo with password from PI_SSH_PASS",
        )
        parser.add_argument("args", nargs=argparse.REMAINDER, help="remote command verbatim")
        args = parser.parse_args()

        def attempt():
            if args.upload:
                upload_file(args.upload[0], args.upload[1])
                return f"uploaded {args.upload[0]} -> {args.upload[1]}"
            if args.download:
                download_file(args.download[0], args.download[1])
                return f"downloaded {args.download[0]} -> {args.download[1]}"
            cmd = " ".join(args.args).removeprefix(" --")
            if not cmd:
                parser.error("a command is required")
            status, text = run_command(cmd, timeout=args.timeout, sudo=args.sudo)
            print(text)
            raise SystemExit(status)

        for attempt_index in range(args.retry + 1):
            try:
                print(attempt())
                break
            except Exception as exc:  # connectivity errors, retry-able
                if attempt_index >= args.retry:
                    raise
                print(f"SSH error ({exc}); retrying {attempt_index + 1}/{args.retry}...",
                      file=sys.stderr)
                time.sleep(6)
    except paramiko.AuthenticationException:
        print("SSH authentication failed", file=sys.stderr)
        sys.exit(3)
    except Exception as exc:  # connectivity / parse errors
        print(f"SSH error: {exc}", file=sys.stderr)
        sys.exit(4)
