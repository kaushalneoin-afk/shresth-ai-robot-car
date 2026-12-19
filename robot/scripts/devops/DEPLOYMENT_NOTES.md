# Deployment Notes - v2.4.1

## Voice Command Fix: "reverse" Keyword

**Issue**: `shresth reverse` was parsed as `query` instead of `move`.

**Root Cause**: 
- "reverse" was missing from `MOVE_KEYWORDS` set in `robot/app/voice/__init__.py`
- The `parse()` method only checked for "back" in the reverse direction handler, not "reverse"

**Fix Applied**:
1. Added `"reverse"` to `MOVE_KEYWORDS` set (line 258)
2. Modified line 422 to check `"back" in norm or "reverse" in norm`

**Files Changed**:
- `robot/app/voice/__init__.py`

**Verification**:
```
shresth forward -> move  ✓
shresth reverse -> move   ✓
shresth turn left -> move ✓
shresth turn right -> move ✓
shresth stop -> stop      ✓
shresth drive -> move     ✓
```

## Always-Listening UI Status

The robot UI should show "always listening" (not "stopped"). 

**Key Implementation**:
- `VoiceService._activity('listening')` is called on startup
- The `_reply_loop` thread maintains the listening state
- `ControlCenter` renders status from `event_bus` events

**Check Files**:
- `robot/app/voice/service.py`: `_activity()` method, `_reply_loop`, `last_turn`
- `robot/app/ui/control_center.py`: Status panel rendering
- `robot/app/core/event_bus.py`: Event dispatch for status updates

## Deployment Pipeline

- PowerShell controller: `robot/scripts/devops/Deploy-Shresth.ps1`
- SSH via Windows OpenSSH client
- One SSH connection per command (no persistent sessions to avoid rate limits)
- All motor commands pass through `CommandArbiter → SafetyGate → MotorService → ESP32`

## Post-Deployment Verification

After deploy, verify on Pi:
```bash
systemctl is-active shresth-robot.service
journalctl -u shresth-robot.service -n 20 --no-pager
```