# Phase 6 — Local AI agent (Ollama)

## What this is

An onboard assistant that runs entirely on the Pi against a local Ollama model.
It can read robot state, explain what it sees, and **request** missions. It is
advisory: it has no path to a motor.

## Safety boundary (the important part)

The agent is constructed with a read-only state provider and a mission
requester callback. It is never given a `MotorService`, a `SafetyGate`, a
`DeterministicMotionController`, or an `Esp32LinkClient` — and
`tests/test_ai_agent.py` asserts those attributes cannot exist on it.

Any movement it asks for takes the existing mandatory path:

```
operator text
  -> AIAgent.ask()                     (this subsystem; local LLM)
  -> tool call e.g. navigate_to        (validated, app/ai/tools.py)
  -> UserIntent                        (app/ai/intent.py, deterministic)
  -> MissionPlanner                    (app/missions/planner.py)
  -> NavigationEngine                  (app/navigation/engine.py)
  -> MotorService.request()            (app/safety/service.py)
  -> DeterministicMotionController.compute()
  -> SafetyGate.filter()               (app/safety/gate.py)
  -> Esp32LinkClient.send_motor()
  -> ESP32 -> BTS7960
```

The gate can still refuse any of it. A refused request returns a failed tool
result, not motion.

What the agent **cannot** do, by construction and by test:

| Not possible | Enforced by |
|---|---|
| produce a duty / velocity / PWM value | no tool takes one; `test_no_tool_accepts_speed_or_duty` |
| smuggle a speed into a motion tool | strict schema, `additionalProperties: false` |
| arm/disarm the safety gate | no such tool; no gate reference |
| clear an E-stop latch | no such tool |
| stop the robot | **no E-stop tool exists at all** — see below |
| write a raw frame | no link reference; protocol never imported |
| block the tick loop | hard timeouts, bounded tool rounds, every exception caught |

### Why there is no E-stop tool

AGENTS.md rule 1 forbids depending on the model for emergency stopping. Stopping
lives in `MotorService.stop()` / `SafetyGate.request_estop()` and the hardware
watchdog, all of which work with the LLM absent. A model that is hung, slow, or
confused cannot be the thing that decides whether the robot can stop.

When you type "emergency stop" with the LLM down, the agent replies that stopping
is an operator action through the safety layer. It does **not** claim to have
stopped anything, and it cannot.

## Tools

15 tools, every one schema-validated before its handler runs.

**Read (no side effects):** `get_robot_status`, `get_battery`, `get_sensor_state`,
`get_camera_state`, `get_mission_state`

**Mission lifecycle (change state, emit no motion):** `create_mission`,
`pause_mission`, `resume_mission`, `cancel_mission`

**Motion requests (delegated, still gate-checked):** `navigate_to`,
`start_patrol`, `return_to_dock`, `follow_person`

**Perception / information:** `analyze_scene`, `search_web`

Validation is strict on purpose — unknown tool names, unknown keys, missing
required keys, wrong types, bools where integers belong, out-of-range numbers,
and enum violations are all rejected **before** the handler runs. A hallucinated
argument cannot reach a subsystem. A handler that raises `LookupError` (no
camera, no search endpoint) is reported as `unavailable: true` so the model says
"that isn't available" instead of inventing a result.

## What the real model got wrong (and how the code stops it)

Testing on the Pi surfaced three failures that prompt wording alone did not
prevent. Each is now enforced deterministically, with a regression test.

**1. False promise of an action.** `qwen2.5vl:3b` answered *"Requesting
navigation to waypoint w2."* and returned an empty `tools` array. The operator
would have believed the robot was moving while nothing had been requested. A
prompt section with worked examples fixes the common case, but prompt wording is
not a safety property, so `_no_false_promise()` enforces it: if the operator
asked for an action, the reply narrates one, and no motion tool returned
`ok=true`, the promise is stripped and the operator is told plainly that nothing
was sent to the controller.

**2. A refused mission reported as success.** `ToolRegistry.execute()` returned
`ok=true` whenever a handler *ran*, even when the delegated planner answered
`{"ok": false, "reason": "gate refused"}`. A closed gate or latched E-stop would
have been announced to the operator as a completed request. Handlers that
explicitly report `ok: false` now produce a failed `ToolResult` carrying the
reason.

**3. Invented sensor readings.** `get_sensor_state` returned
`front_left: None` (no echo) and the model answered *"Nearest reading is 44 cm at
front_left."* Nothing reported 44. The hallucination ran in the unsafe
direction, because a missing echo reads as a clear path. `_ground_in_tool_data()`
now requires every numeric literal in a reply to be traceable to tool data or the
state snapshot; unsourced numbers are replaced with the raw tool output, and a
failed tool yields a statement of the failure rather than a measurement.

All three log their suppression (`false_promise_suppressed`,
`ungrounded_numbers_suppressed`) so a working assistant cannot quietly conceal
how often it was overruled.

## Fallback

`llm.enabled` defaults to **false**. The robot is fully usable with no LLM.

When Ollama is missing, slow, or returning garbage, `ask()` returns a degraded
answer from the deterministic rule layer (`app/ai/intent.py`) and the robot keeps
working for manual, bench, and safety operation. Verified by `bench_llm_agent.py
--offline`, which produces real state answers with no server running.

Degradation is also triggered by: total timeout budget exhausted, non-JSON
response, empty response, and any unexpected exception. `ask()` never raises.

## Configuration

`llm:` section in `configs/robot.default.yaml`. Env overrides for benching:

```bash
PIEBOT_LLM_ENABLED=true
PIEBOT_LLM_BASE_URL=http://192.168.1.60:11434
PIEBOT_LLM_MODEL=qwen3:1.7b
PIEBOT_LLM_TIMEOUT_S=20
```

### Model choice for the Pi 4

`qwen2.5:0.5b-instruct` for text. Vision is **off by default**
(`llm.vision_enabled: false`) and that is a RAM decision, not an oversight: a
resident vision model costs ~1.3 GB on a 3.8 GB board and one look measured
320-406 s (Moondream, 2026-10-16), while the deterministic ONNX fast tiers answer
the same bench in 33-920 ms and need no RAM beyond themselves.

The tiers and the VLM are therefore configured independently:
`vision.fast_tiers_enabled` wires the ONNX answerer, `llm.vision_enabled` alone
decides whether a language model may be asked to describe a frame. With the VLM
off, an open-ended visual question is answered by a refusal that names the reason
(`llm.vision_enabled is false`), never by the text model inventing a description
of a frame it never received.

## Conversation logging

Two separate things:

- `ConversationMemory` — bounded in-RAM turn history (default 8), thread-safe.
- `ConversationLog` — append-only JSONL, hard-capped at 2 MB with rotation.

Privacy rules, each covered by a test:

1. No camera frames or image blobs are ever written.
2. Secrets redacted by key name (`password`, `token`, `api_key`, `authorization`,
   `cookie`, …) at any nesting depth.
3. Long strings truncated.
4. `max_bytes: 0` disables persistence entirely.

`redact()` is also applied to the state summary sent to the model, so a newly
added config field cannot silently leak a credential.

## Measured on the Pi 4

Numbers from the real device, not estimates. The 2026-10-16 set below came out of
the running `shresth-vision.service` (vision-only mode), i.e. spoken audio into
the real microphone, answered and spoken back:

| Operation | Latency |
|---|---|
| ONNX session load | 0.21 s |
| First ONNX inference after load (cold) | 3.6-4.4 s |
| Fast tier - colour | 33-44 ms |
| Fast tier - fingers | 204-248 ms |
| Fast tier - objects | 735-920 ms |
| Fast tier - person | 831 ms |
| Text model turn, `qwen2.5:0.5b-instruct` | 0.89-2.03 s |
| One Moondream look (VLM, off in shipping config) | 320-406 s |

The cold 3.6-4.4 s first inference is why the detector is warmed by the slow
status prober instead of by the first spoken question: measured on the same
service run, the very first spoken ask paid 735 ms and 248 ms, not the warm-up.

Consequences of the memory ceiling, unchanged:

- Only one large model may be resident. That is why the shipping config keeps the
  VLM off and lets the 10.7 MB ONNX model carry visual answers.
- `--offline` mode costs nothing and should stay the default for bench work.

## Verifying on the Pi

```bash
cd /home/krptech/piebot
# fallback path (no Ollama needed)
PIEBOT_LLM_ENABLED=true venv/bin/python scripts/bench_llm_agent.py --offline
# real model
PIEBOT_LLM_ENABLED=true venv/bin/python scripts/bench_llm_agent.py
```

Both benches have **no motor path** — no gate, no link, no MotorService. The
mission requester only records requests and never executes them. Output ends with
`MOTOR FRAMES SENT: 0`.

## Status

| Item | State |
|---|---|
| Config section + env overrides | software-verified |
| Tool schemas + validation | software-verified |
| Safety boundary (no motor access) | software-verified |
| Fallback / degraded behaviour | software-verified, run on the Pi |
| Ollama 0.35.0 installed on Pi | installed, service active |
| `qwen2.5vl:3b` pulled | installed, 3.2 GB, verified generating |
| Real model replies | **verified on Pi** — 24-74 s per turn, see above |
| Tool calls executed from real model | **verified** — `get_battery`, `get_sensor_state`, `navigate_to` |
| False-promise / hallucination guards | **verified against real model output** |
| `analyze_scene` vision path | **UNVERIFIED** — no camera wired to the agent |
| `follow_person` | **UNVERIFIED** — no person detector exists; returns `unavailable` |
| `search_web` | **UNVERIFIED** — no search endpoint configured |

**Nothing here is hardware-verified for autonomy.** The LLM layer is
software-verified only. Autonomous navigation remains
`SIMULATION-VERIFIED ONLY` per `docs/HARDWARE_BASELINE.md`.
