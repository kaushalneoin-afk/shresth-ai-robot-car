#!/usr/bin/env pwsh
<#
.SYNOPSIS
    Discovers the SHRESTH AI Raspberry Pi runtime without changing it.
#>
[CmdletBinding()]
param(
    [string]$PiHost = $(if ($env:SHRESTH_PI_HOST) { $env:SHRESTH_PI_HOST } else { '192.168.1.64' }),
    [string]$PiUser = $(if ($env:SHRESTH_PI_USER) { $env:SHRESTH_PI_USER } else { 'krptech' })
)

$ErrorActionPreference = 'Stop'
$remote = @'
set -u
printf '%s\n' '=== IDENTITY ==='
id
hostname
printf '%s\n' '=== PROJECT CANDIDATES ==='
for d in /home/krptech/piebot /home/krptech/piebot/robot /home/krptech/piebot/release_v241/robot; do
  if [ -e "$d" ]; then printf 'FOUND %s\n' "$d"; fi
done
printf '%s\n' '=== SERVICES ==='
systemctl list-unit-files --type=service --no-legend 2>/dev/null | grep -Ei 'shresth|piebot' || true
systemctl list-units --type=service --all --no-legend 2>/dev/null | grep -Ei 'shresth|piebot' || true
printf '%s\n' '=== UNIT CONTENT ==='
for u in shresth-robot.service shresth-core.service shresth-vision.service shresth-kiosk.service; do
  if systemctl cat "$u" >/dev/null 2>&1; then
    printf -- '--- %s ---\n' "$u"
    systemctl cat "$u"
  fi
done
printf '%s\n' '=== PYTHON ==='
command -v python3 || true
/home/krptech/piebot/venv/bin/python --version 2>/dev/null || true
printf '%s\n' '=== SYNCTHING ==='
command -v syncthing || true
systemctl is-active syncthing.service 2>/dev/null || true
systemctl --user is-active syncthing.service 2>/dev/null || true
printf '%s\n' '=== SSH ==='
sshd -T 2>/dev/null | grep -E '^(maxstartups|maxsessions|logingracetime|usedns)' || true
printf '%s\n' '=== DISK ==='
df -h /home/krptech/piebot 2>/dev/null || true
'@
& (Join-Path $PSScriptRoot 'Invoke-Pi.ps1') -Command $remote -PiHost $PiHost -PiUser $PiUser
exit $LASTEXITCODE
