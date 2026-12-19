"""Point the live config at the Hindi ear, in place, with the old lines kept.

Deliberately not a file replacement: `configs/robot.default.yaml` on this board
carries on-device edits that are not in the repository copy, so overwriting it
from here would silently discard them. Every change below is an exact-string swap
on one line, each one asserted to match exactly once, and the value it replaces is
written back as a comment so rolling the ear back is a one-line edit.
"""
from pathlib import Path

P = Path("/home/krptech/piebot/configs/robot.default.yaml")
text = P.read_text(encoding="utf-8")

HI = ("  # The English ear printed Latin words for Hindi speech, so the\n"
      "  # deterministic matchers found nothing and every spoken question fell\n"
      "  # through to the 9-27 s model or was dropped as 'not an ask'. Measured\n"
      "  # 2026-11-02 with /tmp/hindi_ear_check.py: this model prints Devanagari\n"
      "  # and 12 of 15 spoken asks land on a deterministic route, including the\n"
      "  # name, which transcribes as exactly 'श्रेष्ठ'. Roll back by restoring\n"
      "  # the commented line below.\n"
      '  # stt_model_path: "~/piebot/models/vosk-model-small-en-us-0.15"\n'
      '  stt_model_path: "~/piebot/models/vosk-model-small-hi-0.22"\n')

SWAPS = [
    ('  stt_model_path: "~/piebot/models/vosk-model-small-en-us-0.15"\n', HI),
    ('  wake_word: "shresth"\n', '  wake_word: "श्रेष्ठ"\n'),
    ('  wake_aliases: ["shred"]\n',
     # Every shape here is a distinct codepoint sequence, not a spelling variant
     # somebody guessed: the recognised name, its ष/ट and dropped-र rewrites, and
     # the Latin forms a Hindi model emits when it treats the name as English.
     '  wake_aliases: ["श्रेष्ठ", "श्रेष्ट", "शेष्ठ", "श्रेष्", "श्रोष्ठ",\n'
     '                 "shresth", "shrest", "sresth", "shred"]\n'),
    ('  wake_forms: ["hello", "hi"]\n',
     '  wake_forms: ["नमस्ते", "नमस्कार", "hello", "hi"]\n'),
]

for old, new in SWAPS:
    count = text.count(old)
    if count != 1:
        raise SystemExit(f"ABORT: anchor matched {count} times, expected 1: {old!r}")
    text = text.replace(old, new)

P.write_text(text, encoding="utf-8")
print("config rewritten")
for line in text.splitlines():
    stripped = line.strip()
    if stripped.startswith(("stt_model_path", "wake_word", "wake_aliases",
                            "wake_forms")) or "vosk-model" in stripped:
        print("   ", line)
