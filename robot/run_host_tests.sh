#!/usr/bin/env bash
# Build + run the native firmware host tests on the Pi (g++ available there).
set -euo pipefail
FW=/home/krptech/piebot/esp32/firmware/robot_car
SRC=$FW/src
TESTS=$FW/tests
BUILD=$FW/build/host
mkdir -p "$BUILD"

g++ -std=c++17 -Wall -Wextra -I "$FW" \
  "$SRC/frame.cpp" "$SRC/status.cpp" "$SRC/motor.cpp" \
  "$SRC/sonar.cpp" "$SRC/battery.cpp" "$SRC/robot.cpp" \
  "$TESTS/host_main.cpp" \
  -o "$BUILD/host_tests"

"$BUILD/host_tests"
echo "HOST_TESTS_EXIT=$?"
