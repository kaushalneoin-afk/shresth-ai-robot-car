#!/usr/bin/env python3
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.boot import BootManager
from app.ui.boot import BootUI
from app.ui.face import AnimatedFace, FaceState

def main():
    bm = BootManager()
    bm.start()
    
    ui = BootUI()
    ui.show()
    ui.set_step('booting')
    
    face = AnimatedFace()
    face.set_state(FaceState.BOOTING)
    
    # Simulate checklist progression
    ui.set_step('safety')
    bm.check_safety(esp32_ok=True, watchdog_ok=True, motors_stopped=True, estop_ok=True)
    ui.set_component('Safety', ok=True)
    
    ui.set_step('hardware')
    bm.check_hardware(sensors_ok=True, cameras_ok=True, audio_ok=True)
    for c in ['ESP32', 'Sensors', 'Cameras', 'Audio']:
        ui.set_component(c, ok=True)
    
    ui.set_step('system')
    bm.system_ready(ui_visible=True)
    
    ui.set_step('ai')
    bm.ai_ready()
    ui.set_component('AI System', ok=True)
    
    ui.set_step('ready')
    bm.full_ready()
    ui.mark_ready()
    face.set_state(FaceState.SMILING)
    
    # Keep UI running
    try:
        import time
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass

if __name__ == '__main__':
    main()
