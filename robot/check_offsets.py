from app.config.loader import load_hardware_config
hw = load_hardware_config('robot/configs/hardware.yaml')
for label, mount in hw.controller.ultrasonic.items():
    offset = getattr(mount, 'calib_offset_mm', 'NOT_SET')
    print(f'{label}: offset={offset} mm')