# Automation scripts

All scripts are for *automation and inspection*, never for robot control logic
(that lives in `app/`).

## `sshpi.py` — non-interactive SSH/SFTP to the Pi
Requires `paramiko` (installed in the dev venv). Reads credentials from env:

```
set PI_SSH_HOST=10.12.237.245
set PI_SSH_USER=krptech
set PI_SSH_PASS=...
python scripts/sshpi.py "hostname"
python scripts/sshpi.py --sudo "dmesg | tail"      # sudo via PI_SSH_PASS
python scripts/sshpi.py --upload local.py /home/krptech/x.py
python scripts/sshpi.py --download /home/krptech/x.py local.py
```

`--sudo` feeds the password to `sudo -S`; keep `PI_SSH_PASS` in the session
only, never in the repo. An optional local file `scripts/.pi_creds` (gitignored)
can hold `HOST/USER/PASS` lines for convenience.

## `pi_inspect.sh` / `pi_inspect_sudo.sh` — hardware discovery
Upload and run on the Pi (read-only). `/dev/ttyS0` reading requires the serial
console to be released first (see HARDWARE_BASELINE.md).

## `dev.ps1` (host) / `run_all.sh` (Pi) — test/lint shortcuts
See root README.md.