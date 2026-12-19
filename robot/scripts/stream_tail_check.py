"""How long after the last spoken chunk the Hindi ear still takes to answer.

This drives `app.voice.hardware.VoskSTT` exactly the way `VoiceService` does -
`begin_stream`, one 0.1 s chunk every 0.1 s of audio, `end_stream` - so the number
it prints is the wait an operator feels, not the cost of decoding a whole file in
one call. A decode slower than real time shows up here as a tail greater than zero.

Run alongside the live service, so its CPU is shared: read the tail as an upper
bound on the quiet board, not the board's floor.
"""
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy

sys.path.insert(0, "/home/krptech/piebot")

from app.voice.hardware import VoskSTT  # noqa: E402

CHUNK_S = 0.1
SENTENCES = [
    "श्रेष्ठ तुम कौन हो",
    "मेरी बैटरी कितनी है",
    "नमस्ते",
]


def synth(text: str, path: Path) -> bytes:
    subprocess.run(["espeak-ng", "-v", "hi", "-p", "20", "-s", "130",
                    "-w", str(path), "--", text],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with wave.open(str(path)) as wav:
        rate = wav.getframerate()
        data = numpy.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        out = int(len(data) * 16000 / rate)
        idx = numpy.linspace(0, len(data) - 1, out)
        return numpy.interp(idx, numpy.arange(len(data)),
                            data.astype(numpy.float64)).astype("<i2").tobytes()


def main() -> int:
    stt = VoskSTT(sys.argv[1], 16_000, 40.0)
    tmp = Path("/tmp/stream_tail.wav")
    for sentence in SENTENCES:
        pcm = synth(sentence, tmp)
        width = int(2 * CHUNK_S * 16_000)
        stt.begin_stream()
        t0 = time.monotonic()
        for i in range(0, len(pcm), width):
            stt.feed(pcm[i:i + width])
            time.sleep(CHUNK_S)
        spoken_s = round(len(pcm) / 2 / 16_000, 2)
        last_chunk = time.monotonic()
        text = stt.end_stream()
        tail = round(time.monotonic() - last_chunk, 2)
        print(f"speech={spoken_s}s tail_after_last_chunk={tail}s "
              f"total={round(time.monotonic() - t0, 2)}s heard='{text}' "
              f"err='{stt.last_error}'")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
