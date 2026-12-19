import json, socket
from app.ui.status import resolve_socket_path

s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(5)
s.connect(str(resolve_socket_path()))
buf = b''
while not buf.endswith(b'\n'):
    buf += s.recv(65536)
snap = json.loads(buf)
print(json.dumps(snap, indent=2))
