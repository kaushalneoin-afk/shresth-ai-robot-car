#!/usr/bin/env pwsh
<#
.SYNOPSIS
    Installs/configures the Raspberry Pi side of the Syncthing pipeline.

.DESCRIPTION
    The remote script installs the distro Syncthing package when needed,
    creates a Receive Only source folder at a dedicated staging path, and
    writes a small deployment marker. It never edits the live application
    tree and never starts robot movement.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$WindowsDeviceId,

    [string]$PiHost = $(if ($env:SHRESTH_PI_HOST) { $env:SHRESTH_PI_HOST } else { '192.168.1.64' }),
    [string]$PiUser = $(if ($env:SHRESTH_PI_USER) { $env:SHRESTH_PI_USER } else { 'krptech' }),
    [string]$FolderId = 'shresth-source',
    [string]$ReceivePath = '/home/krptech/piebot/_sync/robot',
    [switch]$SkipPackageInstall
)

$ErrorActionPreference = 'Stop'
if ($WindowsDeviceId -notmatch '^[A-Z2-7]{7}-[A-Z2-7]{7}-[A-Z2-7]{7}-[A-Z2-7]{7}-[A-Z2-7]{7}-[A-Z2-7]{7}-[A-Z2-7]{7}$') {
    throw "Invalid Syncthing device ID: $WindowsDeviceId"
}

$quotedId = $WindowsDeviceId
$quotedFolder = $FolderId
$quotedPath = $ReceivePath
$remote = @"
set -eu
if [ '$SkipPackageInstall' != 'True' ] && ! command -v syncthing >/dev/null 2>&1; then
  if command -v apt-get >/dev/null 2>&1; then
    sudo -n apt-get update -qq
    sudo -n apt-get install -y -qq syncthing
  else
    printf '%s\n' 'No supported package manager found for syncthing.' >&2
    exit 20
  fi
fi
mkdir -p '$quotedPath'
mkdir -p "$HOME/.local/state/syncthing" "$HOME/.config/syncthing"
config="$HOME/.local/state/syncthing/config.xml"
if [ ! -f "$config" ]; then
  syncthing generate --home-directory="$HOME/.local/state/syncthing"
fi
python3 - "$config" '$quotedId' '$quotedFolder' '$quotedPath' <<'PY'
import sys
import xml.etree.ElementTree as ET
config, windows_id, folder_id, receive_path = sys.argv[1:]
ET.register_namespace('', '')
tree = ET.parse(config)
root = tree.getroot()
devices = root.find('device')
if devices is None:
    devices = ET.Element('device')
    root.insert(0, devices)
if not any(d.get('id') == windows_id for d in devices.findall('device')):
    ET.SubElement(devices, 'device', {
        'id': windows_id,
        'name': 'shresth-windows',
        'compression': 'metadata',
        'introducedBy': 'windows',
    })
folders = root.find('folder')
if folders is None:
    folders = ET.Element('folder')
    root.insert(1, folders)
folder = next((f for f in folders.findall('folder') if f.get('id') == folder_id), None)
if folder is None:
    folder = ET.SubElement(folders, 'folder', {
        'id': folder_id,
        'label': 'SHRESTH AI source',
        'path': receive_path,
        'type': 'receiveonly',
        'rescanIntervalS': '30',
        'fsWatcherEnabled': 'true',
        'fsWatcherDelayS': '2',
        'ignorePerms': 'false',
    })
folder.set('type', 'receiveonly')
folder.set('path', receive_path)
if not any(d.get('id') == windows_id for d in folder.findall('device')):
    ET.SubElement(folder, 'device', {'id': windows_id, 'introducedBy': 'windows'})
tree.write(config, encoding='utf-8', xml_declaration=True)
PY
printf '%s\n' "$WindowsDeviceId" > "$HOME/.local/state/syncthing/shresth-windows-device-id"
printf '%s\n' "$FolderId" > "$HOME/.local/state/syncthing/shresth-folder-id"
printf '%s\n' "$ReceivePath" > "$HOME/.local/state/syncthing/shresth-receive-path"
systemctl --user enable syncthing.service 2>/dev/null || true
systemctl --user restart syncthing.service 2>/dev/null || true
sleep 2
printf '%s\n' '=== SYNCTHING DEVICE ID ==='
syncthing device-id --home-directory="$HOME/.local/state/syncthing"
printf '%s\n' '=== SERVICE ==='
systemctl --user is-active syncthing.service 2>/dev/null || true
printf '%s\n' '=== RECEIVE PATH ==='
printf '%s\n' '$quotedPath'
"@

& (Join-Path $PSScriptRoot 'Invoke-Pi.ps1') -Command $remote -PiHost $PiHost -PiUser $PiUser
exit $LASTEXITCODE
