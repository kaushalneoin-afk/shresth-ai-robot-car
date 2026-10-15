"""Measure what qwen2.5vl:3b really costs on this Pi, text and vision.

Run on the Pi: python3 /tmp/llm_probe.py [image.jpg]
Prints per-request wall time plus Ollama's own load/eval timings and the
lowest MemAvailable seen while it worked. No motor, no serial.
"""
from __future__ import annotations

import base64
import json
import sys
import threading
import time
import urllib.request

URL = "http://localhost:11434/api/generate"
OPTIONS = {"num_ctx": 1024, "num_predict": 60, "keep_alive": "60s"}


def mem_available_mb() -> int:
    for line in open("/proc/meminfo", encoding="ascii"):
        if line.startswith("MemAvailable"):
            return int(line.split()[1]) // 1024
    return -1


class Watch(threading.Thread):
    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.low = mem_available_mb()
        self._stop = threading.Event()

    def run(self) -> None:
        while not self._stop.is_set():
            self.low = min(self.low, mem_available_mb())
            self._stop.wait(0.2)

    def stop(self) -> int:
        self._stop.set()
        return self.low


def ask(prompt: str, image_path: str = "") -> dict:
    body: dict = {"model": "qwen2.5vl:3b", "prompt": prompt, "stream": False,
                  "options": dict(OPTIONS)}
    if image_path:
        raw = open(image_path, "rb").read()
        body["images"] = [base64.b64encode(raw).decode("ascii")]
    req = urllib.request.Request(
        URL, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    watch = Watch()
    watch.start()
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=900) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - a failure is the measurement
        return {"error": f"{type(exc).__name__}: {exc}",
                "wall_s": round(time.monotonic() - started, 1),
                "low_mb": watch.stop()}
    wall = time.monotonic() - started
    out = {"wall_s": round(wall, 1), "low_mb": watch.stop(),
           "load_s": round(data.get("load_duration", 0) / 1e9, 1),
           "prompt_tokens": data.get("prompt_eval_count", 0),
           "prompt_s": round(data.get("prompt_eval_duration", 0) / 1e9, 1),
           "tokens": data.get("eval_count", 0),
           "eval_s": round(data.get("eval_duration", 0) / 1e9, 1),
           "answer": (data.get("response") or "").strip()[:220]}
    return out


def main() -> None:
    print("mem_before_mb", mem_available_mb(), flush=True)
    print("== text only ==", flush=True)
    print(json.dumps(ask("What is your name and what can you help me with?"),
                     indent=1), flush=True)
    image = sys.argv[1] if len(sys.argv) > 1 else ""
    if image:
        print("== vision: how many fingers ==", flush=True)
        print(json.dumps(ask("How many fingers are shown in this picture? "
                             "Answer with a number and one short sentence.", image),
                         indent=1), flush=True)
    else:
        print("no image argument given - vision not measured", flush=True)
    print("mem_after_mb", mem_available_mb(), flush=True)


if __name__ == "__main__":
    main()
