#!/usr/bin/env bash
# LEFT channel ALONE at duty 60, held 5 s. Answers: with the whole L298N channel
# to itself, do both left wheels still turn at the same speed?
#
#   left alone, both wheels strong  -> the channel was current-starved by the
#                                      other side; driver/power topology (#106).
#   left alone, one wheel still slow -> that wheel's own path: leads, connector,
#                                      motor or gearbox. Nothing to do with duty.
#
# No config is edited here. No ceiling is raised. --channel left is a velocity
# target whose inner duty lands on zero, so it passes through the controller and
# SafetyGate exactly like a straight command; there is no per-channel raw duty
# path, and the watchdog and e-stop are untouched.
#
# Expect an ARC to the right (the right side coasts), not a straight line.
set -u
CFG=configs/robot.default.yaml
BENCH=/home/krptech/bench
STAMP=$(date +%Y%m%d-%H%M%S)
OUT="$BENCH/leftsolo60-run-${STAMP}.log"

cd /home/krptech/piebot || exit 1

echo "CONFIG_MD5_BEFORE=$(md5sum "$CFG" | cut -d' ' -f1)"
grep -nE 'left_reversed|right_reversed' configs/hardware.yaml
venv/bin/python "$BENCH/read_status.py" 2>&1 \
  | grep -E 'SONAR_CM|ESP32_FLAGS|ESTOP_LATCHED'
if venv/bin/python "$BENCH/read_status.py" 2>&1 | grep -q 'ESTOP_LATCHED True'; then
  echo "REFUSED: ESTOP_LATCHED True -- commanding nothing."
  exit 1
fi

sudo -n systemctl stop shresth-robot
# the chip re-enumerates after the service releases the port; an open inside
# this window commands zero frames and the run would be void.
sleep 12

sudo -u krptech -E HOME=/home/krptech ROBOT_MODE=hardware-test \
  PIEBOT_UART_PORT=/dev/esp32 PYTHONPATH=/home/krptech/piebot \
  venv/bin/python scripts/bench_drive_hold.py --channel left --wheel-duty 60 \
  --hold-s 5 > "$OUT" 2>&1
echo "EXIT=$? LOG=$OUT"
grep -E 'HOLD|SONAR|GATE|frames:|veto reasons|duty values|duty timeline|peak|VERDICT|EXPECTED|ESP32 uptime|flags' "$OUT"

sudo -n systemctl restart shresth-robot
echo "SERVICE=$(systemctl is-active shresth-robot)"
echo "CONFIG_MD5_AFTER=$(md5sum "$CFG" | cut -d' ' -f1)"
echo DONE
