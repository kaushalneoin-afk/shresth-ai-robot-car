"""Run Hindi sentences through the Hindi ear and the real matcher tables.

Nothing here touches the microphone or the running service: speech is synthesised
with the same espeak-ng voice the robot speaks with, decoded by the model named on
the command line, and handed to `app.ai.answer.SpokenAnswerer` exactly as
`VoiceService` would hand it. It answers two questions and nothing else:

  1. what text does this recogniser actually print for spoken Hindi, and
  2. which route does that text take - deterministic, or the 9-27 s model.

Answers are ROUTES only. The facts it reads are the stub `FACTS` below, so no
battery value, distance or status string this prints is a reading of the robot.
"""

import json
import subprocess
import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, "/home/krptech/piebot")

import numpy  # noqa: E402
from vosk import KaldiRecognizer, Model, SetLogLevel  # noqa: E402

from app.ai.answer import SpokenAnswerer  # noqa: E402

# Routing only. Nothing asserted about the real robot from these values.
FACTS = {
    "battery_percent": 71,
    "battery_voltage": 11.8,
    "motion_available": False,
    "camera_available": True,
    "uptime_s": 900,
    "wifi_connected": True,
    # A model really is wired on this board, so a miss here means a slow model call
    # rather than the canned "I did not catch that". Without this key the checker
    # would score those refusals as successes.
    "agent_available": True,
}

VOICE = ["espeak-ng", "-v", "hi", "-p", "20", "-s", "130"]

# The same fifteen asks as the operator intends to say them after the ear went back
# to English: the courtesies in English, because the English recogniser turns Hindi
# speech into unusable Latin garbage (measured 2026-11-02: "नमस्ते" -> "the mass
# the", "धन्यवाद" -> "yeah lot", 1 of 15 matched anything).
EN_SENTENCES = [
    ("greeting", "hello"),
    ("greeting", "hi"),
    ("thanks", "thank you"),
    ("howareyou", "how are you"),
    ("howareyou", "what's up"),
    ("identity", "who are you"),
    ("identity", "tell me about yourself"),
    ("capability", "what can you do"),
    ("battery", "what is the battery level"),
    ("status", "what is your status"),
    ("time", "what time is it"),
    ("describe_front", "what is in front of you"),
    ("camera", "describe the picture from your camera"),
    ("math", "two plus two"),
    ("unknown", "what is the weather tomorrow"),
]
EN_VOICE = ["espeak-ng", "-v", "en-in", "-p", "30", "-s", "150"]

SENTENCES = [
    ("identity", "श्रेष्ठ तुम कौन हो"),
    ("capability", "तुम क्या कर सकते हो"),
    ("greeting", "नमस्ते"),
    ("howareyou", "क्या तुम ठीक हो"),
    ("battery", "मेरी बैटरी कितनी है"),
    ("status", "मेरी स्थिति कैसी है"),
    ("time", "अभी कितने बजे हैं"),
    ("describe_front", "मेरे सामने क्या है"),
    ("sensor_distance", "सामने कितनी दूरी है"),
    ("camera", "कैमरा चलाओ और बताओ क्या दिख रहा है"),
    ("thanks", "धन्यवाद"),
    ("math", "दो जोड़ दो"),
    ("motion", "आगे बढ़ो"),
    ("patrol_status", "पेट्रोल की स्थिति क्या है"),
    ("unknown", "यह मौसम कैसा रहेगा"),
]


def synth(voice: list[str], text: str, path: Path) -> None:
    subprocess.run(voice + ["-w", str(path), "--", text], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def pcm16(path: Path) -> bytes:
    with wave.open(str(path)) as wav:
        rate = wav.getframerate()
        data = numpy.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        data = data.astype(numpy.float64)
        out = int(len(data) * 16000 / rate)
        idx = numpy.linspace(0, len(data) - 1, out)
        resampled = numpy.interp(idx, numpy.arange(len(data)), data)
    return resampled.astype("<i2").tobytes()


def main() -> int:
    model_path = sys.argv[1]
    english = len(sys.argv) > 2 and sys.argv[2] == "en"
    voice = EN_VOICE if english else VOICE
    sentences = EN_SENTENCES if english else SENTENCES
    SetLogLevel(-1)
    started = time.monotonic()
    model = Model(str(model_path))
    load_s = round(time.monotonic() - started, 2)
    print(f"MODEL={Path(model_path).name} ear={'en' if english else 'hi'} "
          f"load_s={load_s}")

    answerer = SpokenAnswerer(lambda: FACTS, robot_name="श्रेष्ठ")
    tmp = Path("/tmp/hindi_ear.wav")
    hits = 0
    for name, sentence in sentences:
        synth(voice, sentence, tmp)
        audio = pcm16(tmp)
        rec = KaldiRecognizer(model, 16000)
        t0 = time.monotonic()
        rec.AcceptWaveform(audio)
        heard = json.loads(rec.FinalResult()).get("text", "").strip()
        decode_s = round(time.monotonic() - t0, 2)
        result = answerer.answer(heard) if heard else None
        route = f"deterministic:{result.topic}" if result else "MODEL"
        if result:
            hits += 1
        print(f"[{name:<16}] wanted='{sentence}'")
        print(f"{'':18}heard='{heard}' decode={decode_s}s route={route}")
    print(f"DETERMINISTIC {hits}/{len(sentences)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
