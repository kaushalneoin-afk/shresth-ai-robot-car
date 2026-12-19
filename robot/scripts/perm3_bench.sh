#!/usr/bin/env bash
# perm3_bench.sh -- three forward permutations, one service outage, in sequence.
#
# All three ask the SAME gate for the SAME kind of straight-ish forward move. None of them
# raises or lowers any declared limit: max_duty, max_forward_speed_mps, max_yaw_deg_s,
# front_clearance_cm, rear_clearance_cm, watchdog and e-stop are all left exactly as shipped.
#
#   R1  linear 0.60 m/s  -> duty 60/60, stagger ON. Left byte ramps alone (no kick, 60 is not
#       below start_kick_threshold_duty 60); right byte coasts 0.8 s then takes the FORCED
#       full-duty 100 kick on release. Two motors ever start at a time.
#   R2  linear 0.59 m/s  -> duty 59/59, stagger ON. 59 < 60 so BOTH bytes kick, still never in
#       the same instant. Maximum stiction help, slightly less holding duty than R1.
#   R3  linear 0.60 + angular +0.632 r/s -> duties 54 (left byte) / 66 (right byte). The
#       quieter byte is the one held off, so this FLIPS the leader: the LEFT pair now waits and
#       receives the forced 100 kick, while the right pair leads by ramping. This is the
#       targeted version of R1 for the side that has been reporting weak.
#
# Every run opens the port afresh, which RESETS the ESP32, and a cold chip reports the rear
# ~2 cm short (measured 2026-10-21: 17.0 warm -> 15.0 cold). The firmware's global
# FW_OBSTACLE_STOP_CM is 15, so a rear sitting near 16 can trip OBSTACLE_STOP mid-hold; one
# veto calls controller.reset() and wipes the stagger, voiding the very thing being tested.
# Hence the waiter below: it fires only when the geometry has room for that offset.
set -u

CFG=/home/krptech/piebot/configs/robot.default.yaml
REPO=/home/krptech/piebot
BENCH=/home/krptech/bench
STAMP=$(date +%Y%m%d-%H%M%S)
WLOG=$BENCH/perm3-$STAMP-waiter.log

ba() { sudo -n systemctl "$1" shresth-robot; }

# One pre-flight verdict, printed as "OK ..." or "WAIT ...". Used both by the live waiter below
# and by `--check`, so the parser can be proved against the real socket without touching hardware.
verdict_from_socket() {
  venv/bin/python "$BENCH/read_status.py" 2>&1 | venv/bin/python -c '
import json, re, sys
txt = sys.stdin.read()
if "ESTOP_LATCHED True" in txt:
    print("WAIT estop latched")
    sys.exit(0)
m = re.search(r"SONAR_CM (\{.*?\})", txt)
if not m:
    print("WAIT no SONAR_CM line on the socket")
    sys.exit(0)
d = json.loads(m.group(1))
f = [d.get("front_left"), d.get("front_center"), d.get("front_right")]
r = d.get("rear")
if not all(isinstance(v, (int, float)) for v in f + [r]):
    print("WAIT a face is not echoing: %s" % d)
elif min(f) >= 27 and r >= 22:
    print("OK fronts %.0f/%.0f/%.0f rear %.0f" % (f[0], f[1], f[2], r))
else:
    print("WAIT fronts %.0f/%.0f/%.0f rear %.0f (need min front >=27 and rear >=22)"
          % (f[0], f[1], f[2], r))
'
}

if [ "${1:-run}" = "check" ]; then
  cd "$REPO" || exit 1
  echo "CHECK_ONLY $(date '+%H:%M:%S') -> $(verdict_from_socket)"
  exit 0
fi

echo "=== PERM3 START $STAMP ==="
cp -f "$CFG" "$BENCH/robot.default.yaml.bak-perm3-$STAMP"
echo "MD5_ORIGINAL=$(md5sum "$CFG" | cut -d' ' -f1)"
grep -nE 'staggered_start_enabled|start_kick_threshold_duty|start_kick_duty|front_clearance_cm|rear_clearance_cm|max_yaw_deg_s' "$CFG"

# Restore the shipped staged start. One line, backed up above; nothing else is edited.
sed -i -e 's/^\(  staggered_start_enabled: \)false/\1true/' "$CFG"
echo "MD5_AFTER_STAGGER_ON=$(md5sum "$CFG" | cut -d' ' -f1)"
grep -nE 'staggered_start_enabled' "$CFG"
grep -q '^  staggered_start_enabled: true' "$CFG" || { echo "ABORT: staged start did not apply"; exit 1; }
diff "$BENCH/robot.default.yaml.bak-perm3-$STAMP" "$CFG"

run_one() {
  local TAG=$1; shift
  local OUT=$BENCH/perm3-$TAG-$STAMP.log
  echo ""
  echo "################ $TAG ################"
  echo "LAUNCH_AT=$(date '+%H:%M:%S')"
  cd "$REPO" || { echo "$TAG VERDICT: VOID (no repo)"; return 1; }
  sudo -u krptech -E HOME=/home/krptech ROBOT_MODE=hardware-test \
    PIEBOT_UART_PORT=/dev/esp32 PYTHONPATH=/home/krptech/piebot \
    venv/bin/python scripts/bench_drive_hold.py --channel both "$@" --hold-s 6 \
    > "$OUT" 2>&1
  if ! grep -q 'HOLD' "$OUT"; then
    echo "$TAG VERDICT: VOID (harness never ran)"; tail -5 "$OUT"; return 1
  fi
  grep -E 'HOLD|approved|vetoed|chip-refused|frames:|veto reasons|duty values|duty timeline|peak|VERDICT|EXPECTED|uptime|flags|SONAR' "$OUT"
}

# ---- pre-flight waiter (motors stay still until this passes) ----
# The socket prints SONAR_CM as JSON, so parse it as JSON. A face that is null means no echo at
# all and can never clear: the gate fails closed on an unknown front, and the firmware's global
# 15 cm obstacle stop would trip on a rear that dips.
cd "$REPO" || exit 1
echo "WAITING FOR GEOMETRY: leave at least 27 cm of clear floor in FRONT and 22 cm BEHIND the robot."
READY=0
for i in $(seq 1 60); do
  VERDICT=$(verdict_from_socket)
  echo "poll $i $(date '+%H:%M:%S') -> $VERDICT"
  case "$VERDICT" in
    OK*) READY=1; echo "PREFLIGHT_OK $VERDICT"; break ;;
  esac
  sleep 5
done
[ "$READY" = 1 ] || { echo "ALL RUNS SKIPPED: pre-flight never cleared. Service was never stopped, no motion occurred."; exit 1; }

echo "STopping service $(date '+%H:%M:%S')"
ba stop
sleep 12
run_one R1 --linear-mps 0.60
echo "--- cooling 45 s ---"; sleep 45
run_one R2 --linear-mps 0.59
echo "--- cooling 45 s ---"; sleep 45
run_one R3 --linear-mps 0.60 --angular-rps 0.632
ba restart
sleep 3

echo ""
echo "=== PERM3 DONE $(date '+%H:%M:%S') ==="
echo "MD5_FINAL=$(md5sum "$CFG" | cut -d' ' -f1)"
grep -nE 'staggered_start_enabled' "$CFG"
echo "SERVICE=$(systemctl is-active shresth-robot)"
venv/bin/python "$BENCH/read_status.py" 2>&1 | grep -E 'SONAR_CM|ESP32_FLAGS|ESTOP_LATCHED'
