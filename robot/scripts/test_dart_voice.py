import getpass
import os
import paramiko

host = os.environ.get("PI_SSH_HOST", "shresth-pi.local")
user = os.environ.get("PI_SSH_USER", "pi")
password = os.environ.get("PI_SSH_PASS") or getpass.getpass(f"Password for {user}@{host}: ")

client = paramiko.SSHClient()
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
client.connect(host, username=user, password=password, timeout=10)

py_cmd = """python3 -c "
import socket, json
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect('/run/user/1000/shresth-status.sock')
s.sendall(json.dumps({'cmd': 'clear_estop'}).encode() + b'\\n')
s.close()
"
"""
stdin, stdout, stderr = client.exec_command(py_cmd)
stdout.read()

stdin, stdout, stderr = client.exec_command('journalctl -u shresth-robot.service -b 0 | grep -E "e-stop" | tail -n 10')
print("=== LOGS AFTER CLEAR ESTOP ===")
print(stdout.read().decode())

client.close()






