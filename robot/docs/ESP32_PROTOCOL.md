# ESP32 <-> Pi Protocol

The Pi and the ESP32 speak one framed, CRC-checked binary protocol. Both the
Python implementation (`app/communication/protocol.py`) and the C++ firmware
(`esp32/firmware/robot_car`) implement this identically. A host-side
C++ conformance harness (`esp32/firmware/robot_car/tests`) plus Python tests
prove the two implementations share the same byte stream.

## Robustness contract

| Mechanism | Where it lives |
| --- | --- |
| Frame sync (`0xAA 0x55`) + length + CRC-8/SAE-J1850 | every frame |
| Command id | `type` byte (comand identity) + `seq` (per-sender rolling transaction id) |
| Acknowledgements | ACK / NACK reply to every command that needs one |
| Heartbeat | Pi -> ESP32 `HEARTBEAT` every `esp32.heartbeat_interval_s` |
| Timeout | ESP32 holds motors if no HEARTBEAT within `esp32.watchdog.timeout_s` |
| Timestamps | ESP32 `STATUS` telemetry carries `uptime_ms` (no wall clock needed) |
| Explicit STOP | MOTOR frame with `brake=1`; accepted even while e-stopped |
| Fault state | `STATUS` flag bank + `DIAG STATS` counters |

The Pi accepts `acknowledgements` at the client level (`Esp32LinkClient`
retries `retries` times on NACK / lost reply, then raises `LinkError`).

## Frame layout (little-endian, no escaping)

```
byte  0      0xAA          sync
byte  1      0x55          sync
byte  2      type          FrameType (command id)
byte  3      seq           rolling u8 (0..255); per-sender transcaction id
byte  4      n             payload length (0..60)
bytes 5..    payload       n bytes
last byte    crc8          CRC-8/SAE-J1850 over bytes 2..(5+n-1)
```

## CRC-8/SAE-J1850

- Poly `0x1D`, init `0xFF`, no reflection in/out, final XOR-out `0xFF`.
- Check vector: `crc8_byte(b"123456789") == 0x4B`.

Golden frames (use them for cross-implementation tests):

```
PING seq=0      -> aa 55 01 00 00 7e
PONG seq=0      -> aa 55 02 00 00 f2
```

## Frame types

| Value | Name | Payload | Direction |
| --- | --- | --- | --- |
| 0x01 | PING | - | Pi -> ESP32 |
| 0x02 | PONG | - | ESP32 -> Pi |
| 0x10 | MOTOR | `i8 left, i8 right, u8 flags(b1=brake)` | Pi -> ESP32 |
| 0x11 | ESTOP | - | Pi -> ESP32 |
| 0x12 | RESET | - | Pi -> ESP32 |
| 0x20 | ACK | - | ESP32 -> Pi |
| 0x21 | NACK | - | ESP32 -> Pi |
| 0x31 | HEARTBEAT | - | Pi -> ESP32 |
| 0x32 | STATUS | `u8 status_flags, u32 uptime_ms` | ESP32 -> Pi |
| 0x40 | BATTERY_POLL | - | Pi -> ESP32 |
| 0x41 | BATTERY_RESP | `u16 voltage_mv` | ESP32 -> Pi |
| 0x50 | SONAR_ALL | `u16 interval_us` | Pi -> ESP32 |
| 0x51 | SONAR_RESP | `4x u16 dist_cm (0xFFFF=none) + u8 validity bitmap` | ESP32 -> Pi |
| 0x52 | DIAG | `u8 subcommand [u8 args...]` | Pi -> ESP32 |
| 0x53 | DIAG_RESP | `u8 echoed subcommand + ASCII lines` (total <= 59 B) | ESP32 -> Pi |

## STATUS flags (`0x32` payload byte 0) — bit-identical to firmware

| Bit | Mask | Meaning |
| --- | --- | --- |
| 0 | 0x01 | ESTOP_LATCHED — e-stop active, motors held until RESET |
| 1 | 0x02 | WATCHDOG_STOP — heartbeat lost, motors held |
| 2 | 0x04 | OBSTACLE_STOP — a sonar reading broke the obstacle threshold |
| 3 | 0x08 | SONAR_FAULT — a triggered sensor has NEVER echoed since boot (firmware ≥ 2.3.0; a beam that once echoed and now times out is open space and does not set this bit) |
| 4 | 0x10 | BATTERY_LOW — ADC below `low_voltage_mv` |
| 5 | 0x20 | BATTERY_CRITICAL — ADC below `critical_voltage_mv` |
| 6 | 0x40 | MOTOR_FAULT — duty clamp/deadzone sanity failure |
| 7 | 0x80 | POWERED_ON — informational: report follows this boot |

`uptime_ms` (payload bytes 1..4) is the ESP32 millisecond uptime — the ESP32
has no wall clock, so all telemetry is timestamped relative to boot.

## DIAG subcommands (`0x52`)

| Value | Name | Reply |
| --- | --- | --- |
| 0x01 | INFO | firmware id/version, uptime_ms |
| 0x02 | PINS | active GPIO map (from `config/wiring.h`), `m<en,rpwm,lpwm per side> s<trigs> <echoes> a<adc> e<estop> l<led>` — six motor fields, left module first. Nothing on the wire proves that order except `test_simulator_diag_pins_matches_generated_wiring`, so it is a tested contract, not a comment. |
| 0x03 | STATS | counters: rx frames, crc errors, nacks, estops, motor cmds |
| 0x04 | WATCHDOG_CFG | configured timeouts and thresholds |
| 0x05 | SELF_TEST | non-motion self test: battery mV, sonar validity, halted state |

## Motor contract

- Duties are in `[-100, 100]`. The ESP32 MUST clamp independently and refuse
  values outside this range (return NACK).
- `brake` flag: pull both channels to brake state. On the BTS7960 (firmware
  >= 2.4.0) that means the enable stays **HIGH** with RPWM and LPWM both HIGH —
  a powered slow decay. On the old L298N map the same flag zeroed the enable, so
  it braked in name and coasted on the bench.
- Motion mapping (left/right duty): both + = forward, both - = reverse,
  unequal = turn (differential drive), one zero = pivot on one side.
- On any latching ESTOP, the ESP32 holds motors at zero/brake until a RESET
  frame. A MOTOR frame with `brake=1` is always ACKed (it is consistent with a
  stop), even while latched.
- Watchdog and obstacle holds also NACK non-brake MOTOR frames; brake frames
  are always ACKed.

## Watchdog

- The Pi sends HEARTBEAT every `esp32.heartbeat_interval_s`.
- If the ESP32 has not heard a HEARTBEAT within
  `esp32.watchdog.timeout_s`, it MUST hold motors at zero/brake immediately
  (`WATCHDOG_STOP` set) and stay safe until heartbeat resumes.
- No firmware change disables this watchdog.

## Ordering

The Pi never sends MOTOR frames without a recent approved gate decision, and
`MotorService` (Pi) is the only Pi-side component that calls the link client.
The ESP32 is the last line of defense: it independently clamps, approves, and
can stop.