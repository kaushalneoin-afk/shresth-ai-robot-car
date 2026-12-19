"""Speak a sentence through the running robot's own voice path.

`aplay` to the default sink was silent on this board - the speaker the robot uses
is the ALSA device its TTS backend selects - so a loop-back test has to go through
that same backend. This sends the `say` command over the AF_UNIX status socket,
which the runtime hands to the announcement queue a greeting already uses.

Purpose: make the microphone hear a known Hindi sentence, so one real turn can be
measured (capture, decode, route, first audio) instead of estimated.
"""
import sys
import time

sys.path.insert(0, "/home/krptech/piebot")

from app.ui.status import StatusClient, resolve_socket_path  # noqa: E402

text = sys.argv[1] if len(sys.argv) > 1 else "धन्यवाद"
client = StatusClient(str(resolve_socket_path(None)), timeout_s=5.0)
if not client.connect():
    raise SystemExit(f"could not reach the status socket: {client.last_error}")
ok = client.send({"cmd": "say", "text": text})
print(f"sent={ok} text='{text}' error='{client.last_error}'")
client.close() if hasattr(client, "close") else None
time.sleep(0.5)
