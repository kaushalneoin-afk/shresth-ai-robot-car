# PHASE 15: CONTROLLED PHYSICAL ROBOT VALIDATION

## SAFETY RULES
- WHEELS LIFTED for bench tests when possible
- VERY LOW SPEED for dangerous physical tests
- Physical emergency stop always available
- STOP on first critical failure and diagnose
- NEVER mark PASS without evidence

## TEST ORDER (30 TESTS)

T01: ESP32 communication [PHYSICAL] - EXPECTED: ESP32 responds to ping
T02: Emergency stop [PHYSICAL] - EXPECTED: E-stop halts motors
T03: Single motor test [PHYSICAL] - EXPECTED: Single motor runs at low speed
T04: Each motor individually [PHYSICAL] - EXPECTED: All 4 motors run individually
T05: Left-side motors [PHYSICAL] - EXPECTED: Left pair runs together
T06: Right-side motors [PHYSICAL] - EXPECTED: Right pair runs together
T07: Forward [PHYSICAL] - EXPECTED: Moves forward at low speed
T08: Reverse [PHYSICAL] - EXPECTED: Moves backward at low speed
T09: Left turn [PHYSICAL] - EXPECTED: Turns left
T10: Right turn [PHYSICAL] - EXPECTED: Turns right
T11: Ultrasonic front-left [PHYSICAL] - EXPECTED: Reading in cm
T12: Ultrasonic front-center [PHYSICAL] - EXPECTED: Reading in cm
T13: Ultrasonic front-right [PHYSICAL] - EXPECTED: Reading in cm
T14: Rear ultrasonic [PHYSICAL] - EXPECTED: Reading in cm
T15: Camera [PHYSICAL] - EXPECTED: Frames captured
T16: Microphone [PHYSICAL] - EXPECTED: Audio detected
T17: Speaker [PHYSICAL] - EXPECTED: Audio plays
T18: Display/touch [PHYSICAL] - EXPECTED: Display responsive
T19: Battery monitoring [PHYSICAL] - EXPECTED: Voltage reading
T20: ESP32 heartbeat failure [PHYSICAL] - EXPECTED: System detects loss
T21: Obstacle emergency stop [PHYSICAL] - EXPECTED: Stops on obstacle
T22: Kiosk touchscreen emergency stop [PHYSICAL] - EXPECTED: E-stop from the one UI halts the motors
T23: AI command safety gate [PHYSICAL] - EXPECTED: AI commands gated by safety
T24: Manual driving [PHYSICAL] - EXPECTED: Manual control works
T25: Slow autonomous movement [PHYSICAL] - EXPECTED: Safe autonomous motion
T26: Obstacle avoidance [PHYSICAL] - EXPECTED: Avoids obstacles
T27: Mission execution [PHYSICAL] - EXPECTED: Mission completes
T28: Return-to-home [PHYSICAL] - EXPECTED: Returns to home
T29: Return-to-dock simulation [PHYSICAL] - EXPECTED: Docking logic works
T30: Full mission [PHYSICAL] - EXPECTED: End-to-end mission works