#!/usr/bin/env python3
"""
Advanced Voice Enhancement Pipeline for SHRESTH AI
Implements software-level noise cancellation, echo cancellation, and voice enhancement
using PulseAudio, RNNoise, and WebRTC AEC.
"""

import subprocess
import os
import sys
import json
import logging

logging.basicConfig(level=logging.INFO, format='[%(levelname)s] %(message)s')
log = logging.getLogger(__name__)

def run_cmd(cmd, check=True):
    """Run command and return result."""
    result = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if check and result.returncode != 0:
        logging.error(f"Command failed: {cmd}\n{result.stderr}")
    return result

def get_capture_card():
    """Get the primary capture card (iBall 360 Meet X)."""
    result = run_cmd("cat /proc/asound/cards", check=False)
    for line in result.stdout.split('\n'):
        if 'UACDemoV1' in line or 'Jieli' in line or '360Meet' in line or 'iBall' in line:
            parts = line.strip().split()
            if parts and parts[0].isdigit():
                return parts[0]
    # Fallback: find first USB audio capture card
    for line in result.stdout.split('\n'):
        if 'USB-Audio' in line and 'capture' not in line.lower():
            parts = line.strip().split()
            if parts and parts[0].isdigit():
                return parts[0]
    return None

def get_capture_card():
    """Get the primary capture card (iBall 360 Meet X)."""
    result = run_cmd("cat /proc/asound/cards", check=False)
    for line in result.stdout.split('\n'):
        if 'UACDemoV1' in line or 'Jieli' in line or '360Meet' in line or 'iBall' in line:
            parts = line.strip().split()
            if parts and parts[0].isdigit():
                return parts[0]
    # Fallback: find first USB audio capture card
    for line in result.stdout.split('\n'):
        if 'USB-Audio' in line and 'capture' not in line.lower():
            parts = line.strip().split()
            if parts and parts[0].isdigit():
                return parts[0]
    return None

def setup_pulseaudio_echo_cancel(capture_card, source_name='robot_voice_capture'):
    """Setup PulseAudio module-echo-cancel with WebRTC AEC for advanced echo cancellation."""
    script = f"""
# Load WebRTC-based echo cancellation module
# WebRTC AEC is Google's industry-standard acoustic echo canceller
.load-module module-echo-cancel \\
    source_name={source_name} \\
    sink_name=robot_voice_playback \\
    aec_method=webrtc \\
    aec_args="analog_gain_control=0 digital_gain_control=1" \\
    source_master=alsa_input.hw:{capture_card},0 \\
    sink_master=alsa_output.hw:0,0

# Set as default source for voice capture
set-default-source {source_name}

# Optional: Add noise suppression (rnnoise) if available
# .load-module module-ladspa-sink \\
#     sink_name=robot_voice_denoised \\
#     master=robot_voice_playback \\
#     plugin=librnnoise.so \\
#     label=noise_suppressor \\
#     control=0.5
"""
    return script

def setup_rnnoise_denoising(source_name='robot_voice_capture', denoised_name='robot_voice_denoised'):
    """Setup RNNoise-based real-time noise suppression using LADSPA plugin."""
    # Check if RNNoise LADSPA plugin is available
    result = run_cmd("ls /usr/lib/ladspa/ | grep -i rnnoise", check=False)
    if 'rnnoise' not in result.stdout:
        return "# RNNoise LADSPA plugin not found. Install with: sudo apt install lsp-plugins-ladspa\n"
    
    script = f"""
# Load RNNoise-based real-time noise suppression
# RNNoise uses recurrent neural networks for real-time noise suppression
.load-module module-ladspa-sink \\
    sink_name={denoised_name} \\
    master=alsa_output.hw:0,0 \\
    plugin=librnnoise.so \\
    label=noise_suppressor \\
    control=0.5  # suppression level (0.0-1.0)

# Create a denoised capture source
.load-module module-remap-source \\
    source_name={source_name}_denoised \\
    master={denoised_name}.monitor \\
    channels=1 \\
    channel_map=mono

set-default-source {source_name}_denoised
"""
    return script

def setup_webrtc_vad_agc(source_name='robot_voice_capture'):
    """Setup WebRTC Voice Activity Detection and Automatic Gain Control."""
    script = f"""
# Load WebRTC VAD + AGC module if available
# Requires module-webrtc-vad (part of pulseaudio-modules-webrtc)
.load-module module-webrtc-vad \\
    source_name={source_name}_vad \\
    master={source_name} \\
    vad_mode=3  # 0=quality, 1=low, 2=medium, 3=aggressive
"""
    return script

def generate_pulseaudio_config(capture_card):
    """Generate complete PulseAudio configuration for maximum noise suppression."""
    config = f"""
# ============================================================
# SHRESTH AI - Maximum Voice Enhancement Pipeline
# ============================================================
# This config enables:
# 1. WebRTC Acoustic Echo Cancellation (AEC)
# 2. RNNoise neural noise suppression (if available)
# 3. WebRTC Voice Activity Detection (VAD)
# 4. Automatic Gain Control (AGC)
# 5. High-pass filter for rumble removal
# ============================================================

# 1. Load echo cancellation with WebRTC AEC (best available)
.load-module module-echo-cancel \\
    source_name=robot_voice_capture \\
    sink_name=robot_voice_playback \\
    aec_method=webrtc \\
    aec_args="analog_gain_control=0 digital_gain_control=1" \\
    source_master=alsa_input.hw:{capture_card},0 \\
    sink_master=alsa_output.hw:0,0

# 2. Add high-pass filter to remove low-frequency rumble (<80Hz)
.load-module module-ladspa-sink \\
    sink_name=robot_voice_hp \\
    master=robot_voice_playback \\
    plugin=highpass_iir \\
    label=highpass_iir \\
    control=80,1  # 80Hz cutoff, 1st order

# 3. Add RNNoise noise suppression (if plugin available)
# This provides neural-network based real-time denoising
.load-module module-ladspa-sink \\
    sink_name=robot_voice_denoised \\
    master=robot_voice_hp \\
    plugin=librnnoise.so \\
    label=noise_suppressor \\
    control=0.5

# 4. Create denoised capture source
.load-module module-remap-source \\
    source_name=robot_voice_denoised_capture \\
    master=robot_voice_denoised.monitor \\
    channels=1 \\
    channel_map=mono

# 5. Add WebRTC VAD for voice activity detection
.load-module module-webrtc-vad \\
    source_name=robot_voice_vad \\
    master=robot_voice_denoised_capture \\
    vad_mode=3

# 5. Apply automatic gain control and high-pass filter to final capture
.load-module module-ladspa-source \\
    source_name=robot_voice_final \\
    master=robot_voice_denoised_capture \\
    plugin=fast_lookahead_limiter \\
    label=fast_lookahead_limiter \\
    control=0,0,1  # limit=0dB, release=0, attack=1

# Set final source as default
set-default-source robot_voice_final

# ============================================================
# Fallback if RNNoise not available: use basic echo cancel only
# ============================================================
"""
    return config

def apply_pulseaudio_config():
    """Apply the PulseAudio configuration."""
    capture_card = get_capture_card()
    if not capture_card:
        logging.error("ERROR: No capture card found")
        return False
    
    logging.info(f"Using capture card: {capture_card}")
    config = generate_pulseaudio_config(capture_card)
    
    # Write to temp file and load
    config_file = '/tmp/robot_voice_enhance.pa'
    with open(config_file, 'w') as f:
        f.write(config)
    
    # Load modules one by one to catch errors
    lines = [line.strip() for line in config.strip().split('\n') if line.strip() and not line.strip().startswith('#')]
    for line in lines:
        if line.startswith('.load-module') or line.startswith('.set-default'):
            cmd = f"pactl {line[1:]}"  # Remove leading dot
            result = run_cmd(cmd, check=False)
            if result.returncode != 0:
                logging.warning(f"Warning: {cmd} failed: {result.stderr.strip()}")
            else:
                logging.info(f"Loaded: {line[:80]}...")
    
    logging.info("PulseAudio voice enhancement pipeline loaded")
    return True

def setup_persistent_config():
    """Create persistent PulseAudio config that loads on boot."""
    config_dir = os.path.expanduser('~/.config/pulse')
    os.makedirs(config_dir, exist_ok=True)
    
    capture_card = get_capture_card()
    if not capture_card:
        logging.error("ERROR: No capture card found")
        return
    
    config = generate_pulseaudio_config(capture_card)
    
    config_file = os.path.join(config_dir, 'robot_voice_enhance.pa')
    with open(config_file, 'w') as f:
        f.write(config)
    
    # Add to default.pa if not already present
    default_pa = os.path.join(config_dir, 'default.pa')
    include_line = f'.include {config_file}'
    
    if os.path.exists(default_pa):
        with open(default_pa, 'r') as f:
            content = f.read()
        if 'robot_voice_enhance.pa' not in content:
            with open(default_pa, 'a') as f:
                f.write(f'\n# Robot voice enhancement\n{include_line}\n')
            logging.info(f"Added include to {default_pa}")
    else:
        with open(default_pa, 'w') as f:
            f.write(f'{include_line}\n')
        logging.info(f"Created {default_pa} with include")

def install_dependencies():
    """Install required packages for maximum noise cancellation."""
    packages = [
        'pulseaudio-module-webrtc',      # WebRTC AEC, VAD, AGC
        'lsp-plugins-ladspa',            # RNNoise LADSPA plugin
        'ladspa-sdk',                    # LADSPA SDK
        'pulseaudio-module-ladspa',      # LADSPA support for PulseAudio
        'webrtc-audio-processing',       # WebRTC audio processing library
    ]
    
    logging.info("Installing voice enhancement dependencies...")
    for pkg in packages:
        result = run_cmd(f"apt-get update && apt-get install -y {pkg}", check=False)
        if result.returncode == 0:
            logging.info(f"Installed: {pkg}")
        else:
            logging.warning(f"Warning: Failed to install {pkg}: {result.stderr.strip()[:100]}")

def main():
    logging.info("=== SHRESTH AI Maximum Voice Enhancement Setup ===")
    
    # Install dependencies
    install_dependencies()
    
    # Setup persistent config
    setup_persistent_config()
    
    # Apply immediately
    apply_pulseaudio_config()
    
    logging.info("=== Voice Enhancement Setup Complete ===")
    logging.info("Restart PulseAudio or reboot to activate all modules:")
    logging.info("  pulseaudio -k && pulseaudio --start")
    logging.info("")
    logging.info("Verify with: pactl list modules | grep -E 'echo-cancel|rnnoise|vad|ladspa'")
    logging.info("")
    logging.info("Test recording: arecord -D robot_voice_final -f S16_LE -r 48000 -c 1 test.wav")

if __name__ == '__main__':
    main()