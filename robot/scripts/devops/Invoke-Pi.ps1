#!/usr/bin/env pwsh
<#
.SYNOPSIS
    Executes one command on the SHRESTH AI Raspberry Pi using Windows OpenSSH.

.DESCRIPTION
    This is the only remote execution helper used by the development pipeline.
    It uses key authentication, verifies the known host identity, makes exactly
    one SSH connection per invocation, and never retries a failed connection.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [string]$Command,

    [string]$PiHost = $(if ($env:SHRESTH_PI_HOST) { $env:SHRESTH_PI_HOST } else { '192.168.1.64' }),
    [string]$PiUser = $(if ($env:SHRESTH_PI_USER) { $env:SHRESTH_PI_USER } else { 'krptech' }),
    [string]$IdentityFile = $(if ($env:SHRESTH_PI_IDENTITY) { $env:SHRESTH_PI_IDENTITY } else { "$HOME\.ssh\id_ed25519" }),
    [int]$ConnectTimeout = 15,
    [int]$ServerAliveInterval = 10,
    [int]$ServerAliveCountMax = 2
)

$ErrorActionPreference = 'Stop'
$target = "$PiUser@$PiHost"
$identity = [Environment]::ExpandEnvironmentVariables($IdentityFile)

if (-not (Test-Path -LiteralPath $identity)) {
    throw "SSH identity not found: $identity"
}
if (-not (Test-Path -LiteralPath "$HOME\.ssh\known_hosts")) {
    throw "SSH known_hosts not found. Run bootstrap_ssh_key.ps1 first."
}

$arguments = @(
    '-o', 'BatchMode=yes',
    '-o', "ConnectTimeout=$ConnectTimeout",
    '-o', 'ConnectionAttempts=1',
    '-o', 'StrictHostKeyChecking=yes',
    '-o', "ServerAliveInterval=$ServerAliveInterval",
    '-o', "ServerAliveCountMax=$ServerAliveCountMax",
    '-i', $identity,
    $target,
    $Command
)

& ssh @arguments
exit $LASTEXITCODE
