#!/usr/bin/env pwsh
<#
.SYNOPSIS
    Installs/configures the Windows side of the SHRESTH AI Syncthing pipeline.

.DESCRIPTION
    Installs Syncthing through winget when available. Generates a deterministic
    Syncthing configuration for a Send Only folder backed by this repository.
    The Pi device and folder are added later by Configure-Syncthing.ps1.
#>
[CmdletBinding()]
param(
    [string]$RepositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path,
    [string]$SyncFolderId = 'shresth-source',
    [string]$PiDeviceId = '',
    [switch]$SkipInstall
)

$ErrorActionPreference = 'Stop'
$configHome = Join-Path $env:LOCALAPPDATA 'Syncthing'
$configPath = Join-Path $configHome 'config.xml'
$certPath = Join-Path $configHome 'cert.pem'
$keyPath = Join-Path $configHome 'key.pem'
$sourcePath = Join-Path $RepositoryRoot 'robot'

if (-not $SkipInstall) {
    $installed = (& winget list --id Syncthing.Syncthing --exact --accept-source-agreements 2>$null) -join "`n"
    if ($installed -notmatch 'Syncthing\s+Syncthing\.Syncthing') {
        & winget install --id Syncthing.Syncthing --exact --silent --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -ne 0) { throw "winget failed to install Syncthing ($LASTEXITCODE)." }
    }
}

$exe = Get-Command syncthing -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source
if (-not $exe) {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'),
        (Join-Path $env:ProgramFiles 'Syncthing'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Syncthing')
    ) | Where-Object { Test-Path $_ }
    $exe = Get-ChildItem $candidates -Filter 'syncthing.exe' -Recurse -ErrorAction SilentlyContinue |
        Select-Object -First 1 -ExpandProperty FullName
}
if (-not $exe) { throw 'Syncthing is installed but syncthing.exe could not be located.' }

New-Item -ItemType Directory -Force -Path $configHome | Out-Null
if (-not (Test-Path -LiteralPath $certPath) -or -not (Test-Path -LiteralPath $keyPath)) {
    & $exe generate --home-directory=$configHome
    if ($LASTEXITCODE -ne 0) { throw 'Syncthing identity generation failed.' }
}

$escapedSource = [Security.SecurityElement]::Escape($sourcePath)
$piDeviceXml = if ($PiDeviceId) {
    "        <device id=`"$PiDeviceId`" name=`"shresth-pi`" compression=`"metadata`" introducedBy=`"windows`"></device>`n"
} else { '' }
$piFolderXml = if ($PiDeviceId) {
    "            <device id=`"$PiDeviceId`" introducedBy=`"windows`"></device>`n"
} else { '' }

$xml = @"
<?xml version="1.0" encoding="UTF-8"?>
<configuration version="37">
    <folder id="$SyncFolderId" label="SHRESTH AI source" path="$escapedSource" type="sendonly" rescanIntervalS="30" fsWatcherEnabled="true" fsWatcherDelayS="2" ignorePerms="false">
        <filesystemType>basic</filesystemType>
        <device id="local" introducedBy="windows"></device>
$piFolderXml    </folder>
    <device id="local" name="shresth-windows" compression="metadata" introducedBy="windows"></device>
$piDeviceXml    <gui enabled="true" tls="false" debugging="false" sendBinaries="false" theme="default"></gui>
    <options><listenAddress>default</listenAddress><globalAnnounceEnabled>true</globalAnnounceEnabled><localAnnounceEnabled>true</localAnnounceEnabled><relaysEnabled>true</relaysEnabled><natEnabled>true</natEnabled><urAccepted>-1</urAccepted><urSeen>3</urSeen><urURL></urURL><urPostInsecurely>false</urPostInsecurely><urInitialDelayS>1800</urInitialDelayS><autoUpgradeIntervalH>0</autoUpgradeIntervalH><upgradeToPreReleases>false</upgradeToPreReleases><keepTemporariesH>1</keepTemporariesH><cacheIgnoredFiles>false</cacheIgnoredFiles><progressUpdateIntervalS>5</progressUpdateIntervalS><limitBandwidthInKbps>0</limitBandwidthInKbps><limitBandwidthOutKbps>0</limitBandwidthOutKbps><reconnectionIntervalS>60</reconnectionIntervalS><setLowPriority>true</setLowPriority><maxFolderConcurrency>0</maxFolderConcurrency><maxConcurrentWrites>2</maxConcurrentWrites><minHomeDiskFree unit="%">1</minHomeDiskFree><overwriteRemoteDeviceNamesOnConnect>false</overwriteRemoteDeviceNamesOnConnect><tempIndexMinBlocks>10</tempIndexMinBlocks><tempIndexMaxBlocks>100</tempIndexMaxBlocks><tempIndexBlockSize>16</tempIndexBlockSize><progressUpdateIntervalS>5</progressUpdateIntervalS><disableFsync>false</disableFsync><maxConcurrentIncomingRequestKiB>0</maxConcurrentIncomingRequestKiB><maxConcurrentOutgoingRequestKiB>0</maxConcurrentOutgoingRequestKiB></options>
</configuration>
"@
[xml]$parsed = $xml
$parsed.Save($configPath)

Write-Host "Syncthing Windows configuration written: $configPath"
Write-Host "Send Only source: $sourcePath"
if ($PiDeviceId) {
    Write-Host "Pi device: $PiDeviceId"
} else {
    Write-Host 'Pi device is not configured yet. Run Configure-Syncthing.ps1 after discovery.'
}
Write-Host "Executable: $exe"
Write-Host "Device ID: $(& $exe device-id --home-directory=$configHome)"
