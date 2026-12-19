"""Load the live config through the real validator and print the voice section.

A config that pydantic rejects takes the service down at the next restart, and the
journal for a refused boot is much harder to read than this line.
"""
import sys

sys.path.insert(0, "/home/krptech/piebot")

from app.config.loader import load_robot_config  # noqa: E402
from app.main import report_addressing, wake_words  # noqa: E402

config = load_robot_config("/home/krptech/piebot/configs/robot.default.yaml")
voice = config.voice
print("stt_model_path:", voice.stt_model_path)
print("wake_word:", repr(voice.wake_word))
print("wake_words:", wake_words(voice))
print("wake_forms:", voice.wake_forms)
print("bare_motion_words:", voice.bare_motion_words)
print("CONFIG_LOADS_OK")
report_addressing(voice)
