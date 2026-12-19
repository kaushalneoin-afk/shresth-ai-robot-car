#!/bin/bash
# Audio optimization script for SHRESTH AI Robot
# Configures optimal microphone settings for voice recognition
# Supports UACDemoV1.0 (current) and iBall 360 Meet X (when connected)

set -euo pipefail

LOG_TAG="shresth-audio-setup"

log() {
    logger -t "$LOG_TAG" "$1"
    echo "[$(date '+%H:%M:%S')] $1"
}

apply_uacdemo_settings() {
    log "Applying optimal settings for UACDemoV1.0 (card 4)"
    # Enable Auto Gain Control (AGC) - critical for consistent voice levels
    amixer -c 4 cset numid=4 on 2>/dev/null || true
    
    # Set capture volume to 100% (147 = -0.94 dB, maximum sensitivity)
    amixer -c 4 cset numid=3 147 2>/dev/null || amixer -c 4 cset numid=3 100% 2>/dev/null || true
    
    # Ensure capture switch is on
    amixer -c 4 cset numid=2 on 2>/dev/null || true
    
    log "UACDemoV1.0 optimized: AGC=on, Volume=147 (100%)"
}

apply_webcam_mic_settings() {
    log "Applying optimal settings for Webcam mic (card 3)"
    # Set capture volume to 70% - lower gain to reduce noise
    amixer -c 3 cset numid=3 70% 2>/dev/null || true
    
    # Ensure capture switch is on
    amixer -c 3 cset numid=2 on 2>/dev/null || true
    
    log "Webcam mic optimized: Volume=70%"
}

detect_iball_360() {
    # Check if iBall 360 Meet X is connected
    # It may appear as:
    # - "iBall" / "360Meet" / "360Meet X" in device name
    # - "UACDemoV10" / "UACDemoV1.0" (the USB audio class name it uses)
    # - "Jieli Technology" (the actual manufacturer)
    # - VID:PID 4c4a:4155 (Jieli Technology)
    arecord -l 2>/dev/null | grep -iE "iball|360meet|360meet|uacdemo|jieli" >/dev/null || \
    lsusb 2>/dev/null | grep -iE "4c4a:4155|jieli|uacdemo" >/dev/null
}

apply_iball_settings() {
    local card_num
    # Find the iBall 360 Meet X card number
    # It may appear as: "iBall", "360Meet", "UACDemoV10", "UACDemoV1.0", "Jieli Technology"
    card_num=$(arecord -l 2>/dev/null | grep -iE "iball|360meet|uacdemo|jieli" | head -1 | sed -n 's/card \([0-9]*\):.*/\1/p')
    
    # Fallback: check lsusb for Jieli Technology VID:PID 4c4a:4155
    if [ -z "$card_num" ]; then
        card_num=$(lsusb 2>/dev/null | grep -iE "4c4a:4155|jieli|uacdemo" | head -1 | sed -n 's/.*Device \([0-9]*\):.*/\1/p')
        # Note: lsusb device number != ALSA card number, but we can try to map it
        # Better approach: find by scanning /proc/asound/cards
        if [ -n "$card_num" ]; then
            card_num=$(cat /proc/asound/cards 2>/dev/null | grep -iE "uacdemo|jieli" | head -1 | sed -n 's/^ *\([0-9]*\) \[.*/\1/p')
        fi
    fi
    
    if [ -n "$card_num" ]; then
        log "iBall 360 Meet X detected on card $card_num - applying optimal settings"
        
        # The iBall 360 Meet X has built-in DSP noise cancellation, AEC, and AGC.
        # We enable hardware AGC and maximize capture volume (147 / 100%) so the
        # built-in 3-mic DSP array picks up speech clearly without digital attenuation.
        
        # Try to find and enable Auto Gain Control if available
        amixer -c "$card_num" cset numid=4 on 2>/dev/null || \
        amixer -c "$card_num" cset name='Auto Gain Control' on 2>/dev/null || true
        
        # Set 100% capture volume (147 = -0.94 dB)
        amixer -c "$card_num" cset numid=3 147 2>/dev/null || \
        amixer -c "$card_num" set "Mic Capture Volume" 100% 2>/dev/null || \
        amixer -c "$card_num" set "Capture Volume" 100% 2>/dev/null || \
        amixer -c "$card_num" cset name='Mic Capture Volume' 100% 2>/dev/null || true
        
        # Ensure capture is enabled
        amixer -c "$card_num" cset numid=2 on 2>/dev/null || \
        amixer -c "$card_num" set "Mic Capture Switch" on 2>/dev/null || \
        amixer -c "$card_num" set "Capture Switch" on 2>/dev/null || true
        
        log "iBall 360 Meet X (card $card_num) optimized: AGC enabled, volume=100%"
        return 0
    fi
    return 1
}

configure_pulseaudio() {
    # Configure PulseAudio for optimal voice recognition
    # Create a module config for the robot's voice capture
    cat > /tmp/robot-voice.pa << 'EOF'
# Robot voice capture optimization
# Load module-echo-cancel for acoustic echo cancellation
.load-module module-echo-cancel aec_method=webrtc aec_args="analog_gain_control=0 digital_gain_control=1" source_name=robot_voice_source sink_name=robot_voice_sink

# Set default source/sink for robot voice
set-default-source robot_voice_source
set-default-sink robot_voice_sink
EOF
    log "PulseAudio config created for echo cancellation"
}

main() {
    log "=== SHRESTH AI Audio Optimization Starting ==="
    
    # Apply current device optimizations
    apply_uacdemo_settings
    apply_webcam_mic_settings
    
    # Check for iBall 360 Meet X
    if detect_iball_360; then
        apply_iball_settings
    else
        log "iBall 360 Meet X not detected. Will auto-configure when connected."
        log "Run this script again after connecting the iBall 360 Meet X."
    fi
    
    # Setup PulseAudio for echo cancellation (optional, run manually if needed)
    # configure_pulseaudio
    
    log "=== Audio optimization complete ==="
    log "Current ALSA capture devices:"
    arecord -l
}

main "$@"