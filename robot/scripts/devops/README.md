# SHRESTH AI Development Pipeline

This directory contains the PowerShell-based deployment pipeline for the SHRESTH AI robot.

## Prerequisites

1. **Windows OpenSSH Client**: Enabled via Windows Settings > Apps > Optional Features
2. **SSH Key Authentication**: Your Ed25519 key at `C:\Users\kaush\.ssh\id_ed25519` must be authorized on the Pi (`~/.ssh/authorized_keys`)
3. **Pi reachable**: IP `192.168.1.64` (or set `SHRESTH_PI_HOST` env var)

## Quick Start (Local Validation)

Before deploying to the Pi, validate locally:

```powershell
pwsh .\robot\scripts\devops\Deploy-Shresth.ps1 -Action voice -Local
```

This tests voice command parsing including the fixed `reverse` keyword.

## Available Commands

| Command | Description |
|---------|-------------|
| `status` | Check Pi SSH + service status |
| `backup` | Create timestamped backup on Pi |
| `sync` | Verify Syncthing sync status |
| `test` | Run validation tests on Pi |
| `deploy` | Upload changed files via scp |
| `restart` | Restart `shresth-robot.service` |
| `logs` | Show recent robot logs (use `-Lines 100`) |
| `voice` | Run voice command parsing test |
| `listen` | Check always-listening configuration |
| `api` | Health check API endpoints |
| `full` | Execute: backup → deploy → test → restart |

## Usage Examples

```powershell
# Local development workflow
pwsh .\robot\scripts\devops\Deploy-Shresth.ps1 -Action voice -Local
pwsh .\robot\scripts\devops\Deploy-Shresth.ps1 -Action test -Local

# Full deploy to Pi (requires SSH key on Pi)
pwsh .\robot\scripts\devops\Deploy-Shresth.ps1 -Action full

# Specific actions
pwsh .\robot\scripts\devops\Deploy-Shresth.ps1 -Action backup
pwsh .\robot\scripts\devops\Deploy-Shresth.ps1 -Action deploy
pwsh .\robot\scripts\devops\Deploy-Shresth.ps1 -Action restart
pwsh .\robot\scripts\devops\Deploy-Shresth.ps1 -Action logs -Lines 100
```

## Safety

- **Motor commands are never auto-executed** after deployment
- Robot starts in safe stopped state
- No ESP32 firmware flashing is performed

## Pi File Paths

- **App Root**: `/home/krptech/piebot`
- **Release**: `/home/krptech/piebot/release_v241/robot`
- **Backup**: `/home/krptech/piebot/_backup_*`
- **State**: `/home/krptech/piebot/state/`

## Recent Fixes

See `DEPLOYMENT_NOTES.md` for the voice command `reverse` keyword fix.