"""Generate physical validation procedure."""
from __future__ import annotations

from app.validation.physical import PhysicalValidation


def main():
    v = PhysicalValidation()
    tests = [
        ("T01", "ESP32 communication", "ESP32 responds to ping"),
        ("T02", "Emergency stop", "E-stop halts motors"),
        ("T03", "Single motor test", "Single motor runs at low speed"),
        ("T04", "Each motor individually", "All 4 motors run individually"),
        ("T05", "Left-side motors", "Left pair runs together"),
        ("T06", "Right-side motors", "Right pair runs together"),
        ("T07", "Forward", "Moves forward at low speed"),
        ("T08", "Reverse", "Moves backward at low speed"),
        ("T09", "Left turn", "Turns left"),
        ("T10", "Right turn", "Turns right"),
        ("T11", "Ultrasonic front-left", "Reading in cm"),
        ("T12", "Ultrasonic front-center", "Reading in cm"),
        ("T13", "Ultrasonic front-right", "Reading in cm"),
        ("T14", "Rear ultrasonic", "Reading in cm"),
        ("T15", "Camera", "Frames captured"),
        ("T16", "Microphone", "Audio detected"),
        ("T17", "Speaker", "Audio plays"),
        ("T18", "Display/touch", "Display responsive"),
        ("T19", "Battery monitoring", "Voltage reading"),
        ("T20", "ESP32 heartbeat failure", "System detects loss"),
        ("T21", "Obstacle emergency stop", "Stops on obstacle"),
        ("T22", "Kiosk touchscreen emergency stop", "E-stop from the one UI halts the motors"),
        ("T23", "AI command safety gate", "AI commands gated by safety"),
        ("T24", "Manual driving", "Manual control works"),
        ("T25", "Slow autonomous movement", "Safe autonomous motion"),
        ("T26", "Obstacle avoidance", "Avoids obstacles"),
        ("T27", "Mission execution", "Mission completes"),
        ("T28", "Return-to-home", "Returns to home"),
        ("T29", "Return-to-dock simulation", "Docking logic works"),
        ("T30", "Full mission", "End-to-end mission works"),
    ]
    for tid, name, exp in tests:
        v.add_test(tid, name, exp)
    print(v.generate_procedure())


if __name__ == "__main__":
    main()
