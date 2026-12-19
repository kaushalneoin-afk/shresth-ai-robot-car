#!/usr/bin/env pwsh
[CmdletBinding()]
param(
    [string]$HostName = ($env:PI_SSH_HOST ?? 'shresth-pi.local'),
    [string]$UserName = ($env:PI_SSH_USER ?? 'pi'),
    [string]$IdentityFile = "$HOME\.ssh\id_ed25519",
    [switch]$VerifyOnly
)

$ErrorActionPreference = 'Stop'
$key = "$IdentityFile.pub"
if (-not (Test-Path -LiteralPath $key)) {
    throw "Public key not found: $key"
}

$askpass = Join-Path $env:TEMP ("shresth-askpass-{0}.exe" -f [guid]::NewGuid().ToString('N'))
$source = @'
using System;
public static class Program
{
    public static int Main()
    {
        Console.Write(Environment.GetEnvironmentVariable("PI_SSH_PASS") ?? string.Empty);
        return 0;
    }
}
'@
Add-Type -TypeDefinition $source -OutputAssembly $askpass -OutputType ConsoleApplication

try {
    $remote = @'
set -eu
umask 077
mkdir -p "$HOME/.ssh"
touch "$HOME/.ssh/authorized_keys"
chmod 700 "$HOME/.ssh"
chmod 600 "$HOME/.ssh/authorized_keys"
key="$(cat)"
grep -qxF "$key" "$HOME/.ssh/authorized_keys" || printf '%s\n' "$key" >> "$HOME/.ssh/authorized_keys"
printf 'KEY_INSTALLED\n'
'@

    $env:SSH_ASKPASS = $askpass
    $env:SSH_ASKPASS_REQUIRE = 'force'
    $env:DISPLAY = 'shresth'
    $env:PI_SSH_PASS = $env:PI_SSH_PASS
    if (-not $env:PI_SSH_PASS) {
        throw 'Set PI_SSH_PASS for the one-time SSH key bootstrap.'
    }

    $publicKey = (Get-Content -LiteralPath $key -Raw).Trim()
    $publicKey | & ssh -o ConnectTimeout=20 -o ConnectionAttempts=1 -o StrictHostKeyChecking=yes "$UserName@$HostName" $remote
    if ($LASTEXITCODE -ne 0) {
        throw "SSH key bootstrap failed with exit code $LASTEXITCODE."
    }
}
finally {
    Remove-Item Env:SSH_ASKPASS -ErrorAction SilentlyContinue
    Remove-Item Env:SSH_ASKPASS_REQUIRE -ErrorAction SilentlyContinue
    Remove-Item Env:DISPLAY -ErrorAction SilentlyContinue
    Remove-Item $askpass -Force -ErrorAction SilentlyContinue
}
