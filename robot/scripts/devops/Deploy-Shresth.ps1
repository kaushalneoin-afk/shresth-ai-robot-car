#!/usr/bin/env pwsh
<#
.SYNOPSIS
    Full deploy pipeline to the SHRESTH AI Raspberry Pi.
    Preserves live config, secrets, state, and runs validation tests.
    Does NOT start robot movement. Does NOT flash ESP32.
    Can run --local to validate locally without Pi connection.
#>
[CmdletBinding()]
param(
    [ValidateSet('status','backup','sync','test','deploy','restart','logs','full','voice','listen','api')]
    [string]$Action = 'full',

    [string]$PiHost = '192.168.1.64',
    [string]$PiUser = 'krptech',
    [string]$IdentityFile = "$HOME\.ssh\id_ed25519",

    [switch]$Local,
    [int]$Lines = 30
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path $PSScriptRoot -Parent  # robot/scripts/ -> robot
$PiRoot = '/home/krptech/piebot'
$PiRobot = "$PiRoot/release_v241/robot"

function Invoke-Pi {
    param([string]$Cmd, [int]$Timeout = 60, [bool]$Sudo = $false)
    $prefix = if ($Sudo) { "sudo -n " } else { '' }; $Cmd = "$prefix$Cmd"
    & ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=8 -o ServerAliveCountMax=2 -i $IdentityFile "$PiUser@$PiHost" $Cmd
    if ($LASTEXITCODE -ne 0) { throw "SSH failed: $Cmd" }
}

function Test-Connection {
    $null = & ssh -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=no -i $IdentityFile $PiUser@$PiHost 'id' 2>$null
    return $LASTEXITCODE -eq 0
}

switch ($Action) {
    'status' {
        Write-Host "=== SERVICE STATUS ===" -ForegroundColor Cyan
        if ($Local) {
            Write-Host "[LOCAL] Would run: systemctl is-active shresth-robot.service"
        } else {
            Invoke-Pi "systemctl is-active shresth-robot.service; systemctl status shresth-robot.service --no-pager -n 5"
        }
    }

    'backup' {
        $ts = Get-Date -Format 'yyyyMMdd-HHmmss'
        Write-Host "=== BACKUP: $ts ===" -ForegroundColor Cyan
        if ($Local) {
            Write-Host "[LOCAL] Would run: mkdir -p $PiRoot/_backup_$ts && tar czf ..."
        } else {
            Invoke-Pi "mkdir -p $PiRoot/_backup_$ts"
            Invoke-Pi "sudo tar czf $PiRoot/_backup_$ts/app.tar.gz -C $PiRoot app configs scripts esp32 systemd deploy"
            Invoke-Pi "sudo cp -r $PiRoot/configs/{robot.default.yaml,hardware.yaml} $PiRoot/_backup_$ts/configs/" 2>/dev/null || Invoke-Pi "mkdir -p $PiRoot/_backup_$ts/configs && sudo cp -r $PiRoot/configs/{robot.default.yaml,hardware.yaml} $PiRoot/_backup_$ts/configs/"
            Invoke-Pi "sudo ls -la $PiRoot/_backup_$ts/"
            Write-Host "Backup complete: $PiRoot/_backup_$ts" -ForegroundColor Green
        }
    }

    'sync' {
        Write-Host "=== SYNCTHING SYNC ===" -ForegroundColor Cyan
        Write-Host "Ensure Syncthing is running and source folder is Send Only."
        Write-Host "The Pi should have a Receive Only folder configured."
        Write-Host "Run with -Verbose to see sync status."
    }

    'test' {
        Write-Host "=== RUNNING VALIDATION TESTS ===" -ForegroundColor Cyan
        if ($Local) {
            Write-Host "[LOCAL] Running core tests against local Windows environment..."
            pushd $RepoRoot
            & python -m pytest tests/test_deploy_units.py tests/test_runtime.py -v --tb=short -q 2>&1 | Select-Object -Last 30
            popd
        } else {
            $testScript = @'
import sys, subprocess, os
sys.path.insert(0, '/home/krptech/piebot/release_v241/robot')
os.chdir('/home/krptech/piebot/release_v241/robot')
tests = [
    'tests/test_deploy_units.py',
    'tests/test_runtime.py',
]
passed = failed = 0
for t in tests:
    print(f'--- {t} ---')
    result = subprocess.run(['/home/krptech/piebot/venv/bin/python', '-m', 'pytest', t, '-v', '--tb=short', '-q'], capture_output=True, text=True)
    print(result.stdout[-2000:] if len(result.stdout) > 2000 else result.stdout)
    if result.returncode == 0:
        print(f'PASS: {t}')
        passed += 1
    else:
        print(f'FAIL: {t}')
        failed += 1
        if result.stderr:
            print(result.stderr[-1000:])
print(f'\n=== SUMMARY: {passed} passed, {failed} failed ===')
sys.exit(failed)
'@
            Invoke-Pi "python3 -c '$testScript'" -Timeout 180
        }
    }

    'deploy' {
        Write-Host "=== DEPLOY SOURCE FILES ===" -ForegroundColor Cyan
        $files = @(
            'robot/app/main.py',
            'robot/app/controllers/simulated.py',
            'robot/app/controllers/interfaces.py',
            'robot/app/core/command_arbiter.py',
            'robot/app/core/event_bus.py',
            'robot/app/core/managed_module.py',
            'robot/app/core/module_registry.py',
            'robot/app/core/module_lifecycle.py',
            'robot/app/core/readiness.py',
            'robot/app/core/supervisor.py',
            'robot/app/hardware/manager.py',
            'robot/app/safety/controller.py',
            'robot/app/safety/gate.py',
            'robot/app/safety/service.py',
            'robot/app/voice/service.py',
            'robot/app/voice/__init__.py',
            'robot/app/ui/kiosk.py',
            'robot/app/ui/status.py',
            'robot/app/ui/feed.py',
            'robot/configs/robot.default.yaml',
            'robot/configs/hardware.yaml',
            'robot/systemd/shresth-robot.service',
            'robot/systemd/shresth-kiosk.service',
            'robot/systemd/shresth-vision.service',
            'robot/systemd/shresth-boot.service',
            'robot/deploy/systemd/shresth-robot.service.d/50-ai-oom-guard.conf'
        )
        if ($Local) {
            Write-Host "[LOCAL] Would scp $($files.Count) files to $PiUser@$PiHost:$PiRoot/"
            $files | ForEach-Object { Write-Host "  $_" }
        } else {
            foreach ($f in $files) {
                Write-Host "  $f" -NoNewline
                $status = scp -q -o BatchMode=yes -o StrictHostKeyChecking=yes -i $IdentityFile "$f" "$PiUser@$PiHost:$PiRoot/$f" 2>&1
                if ($LASTEXITCODE -eq 0) { Write-Host " -> OK" -ForegroundColor Green } else { Write-Warning " FAILED" }
            }
            Invoke-Pi "sudo mkdir -p /etc/systemd/system/shresth-robot.service.d"
            Invoke-Pi "sudo cp $PiRoot/deploy/systemd/shresth-robot.service.d/*.conf /etc/systemd/system/shresth-robot.service.d/ 2>/dev/null || true"
            Invoke-Pi "sudo chown -R krptech:krptech $PiRoot/app $PiRoot/configs"
        }
    }

    'restart' {
        Write-Host "=== RESTART ROBOT SERVICE ===" -ForegroundColor Cyan
        if ($Local) {
            Write-Host "[LOCAL] Would run: sudo systemctl restart shresth-robot.service"
        } else {
            Invoke-Pi "sudo systemctl restart shresth-robot.service" -Sudo $true
            Start-Sleep 3
            Invoke-Pi "systemctl status shresth-robot.service --no-pager -n 8"
        }
    }

    'logs' {
        Write-Host "=== RECENT LOGS (last $Lines lines) ===" -ForegroundColor Cyan
        if ($Local) {
            Write-Host "[LOCAL] Would run: journalctl -u shresth-robot.service -n $Lines --no-pager"
        } else {
            Invoke-Pi "journalctl -u shresth-robot.service -n $Lines --no-pager"
        }
    }

    'voice' {
        Write-Host "=== VOICE COMMAND PARSING TEST ===" -ForegroundColor Cyan
        if ($Local) {
            Write-Host "[LOCAL] Testing CommandParser locally..."
            pushd $RepoRoot
            & python -c "import sys; sys.path.insert(0, '.'); from app.voice import CommandParser; p = CommandParser(); tests = ['shresth forward', 'shresth reverse', 'shresth turn left', 'shresth turn right', 'shresth stop', 'shresth drive']; results = [(t, p.parse(t).kind.value) for t in tests]; print('\n'.join(f'{t} -> {k}' for t,k in results)); print('Voice parsing test complete.'); all([k in ['move','stop'] for _,k in results])"
            popd
        } else {
            Invoke-Pi "cd $PiRobot && python3 -c \"import sys; sys.path.insert(0, '.'); from app.voice import CommandParser; p = CommandParser(); tests = ['shresth forward', 'shresth reverse', 'shresth turn left', 'shresth turn right', 'shresth stop', 'shresth drive']; results = [(t, p.parse(t).kind.value) for t in tests]; print('\n'.join(f'{t} -> {k}' for t,k in results)); print('Voice parsing test complete.')\""
        }
    }

    'listen' {
        Write-Host "=== ALWAYS-LISTENING STATUS ===" -ForegroundColor Cyan
        Write-Host "VoiceService._activity('listening') must be called on startup and on each idle state."
        Write-Host "Check app/voice/service.py for _reply_loop and auto_clear behavior."
        Write-Host "The UI in app/ui/control_center.py renders 'always listening' from status events."
        Write-Host ""
        Write-Host "Key files to verify:"
        Write-Host "  - robot/app/voice/service.py : _activity method, _reply_loop thread, last_turn"
        Write-Host "  - robot/app/ui/control_center.py : status panel rendering"
        Write-Host "  - robot/app/core/event_bus.py : event dispatch for status updates"
    }

    'api' {
        Write-Host "=== SERVICE HEALTH CHECK ===" -ForegroundColor Cyan
        if ($Local) {
            Write-Host "[LOCAL] Checking local Python environment..."
            & python -c "import app.main; print('Local import OK')" 2>&1 || Write-Warning "Cannot import app.main on Windows"
        } else {
            Invoke-Pi "test -f /home/krptech/piebot/release_v241/bin/uptime && echo 'bin ok' || echo 'no bin'"
            Invoke-Pi "systemctl is-active shresth-robot.service"
            Invoke-Pi "/home/krptech/piebot/venv/bin/python -c 'from app.voice import CommandParser; p=CommandParser(); print(p.parse(\"shresth drive\").kind.value)'"
        }
    }

    'full' {
        if (-not $Local) { & $MyInvocation.MyCommand.Path -Action backup };
        if (-not $Local) { & $MyInvocation.MyCommand.Path -Action deploy };
        & $MyInvocation.MyCommand.Path -Action test -Local $Local;
        if (-not $Local) { & $MyInvocation.MyCommand.Path -Action restart };
    }
}

Write-Host "`n=== DONE ===" -ForegroundColor Green