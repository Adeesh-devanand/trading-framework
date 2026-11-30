"""Check that the analyst key cannot forward ports: try a TWS API handshake through an SSH -L tunnel."""
import socket
import struct
import subprocess
import time

S = ["-F", "/dev/null", "-o", "BatchMode=yes", "-o", "UserKnownHostsFile=/home/ec2-user/.ssh/known_hosts"]


def probe(key, user):
    p = subprocess.Popen(["/usr/bin/ssh", *S, "-i", key, "-N", "-L", "14002:127.0.0.1:4002", f"{user}@172.31.47.159"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    time.sleep(5)
    try:
        s = socket.create_connection(("127.0.0.1", 14002), timeout=5)
        msg = b"v100..187"
        s.sendall(b"API\0" + struct.pack(">I", len(msg)) + msg)
        s.settimeout(8)
        data = s.recv(64)
        return f"{len(data)} bytes back" if data else "closed with no data"
    except Exception as exc:
        return f"{type(exc).__name__}"
    finally:
        p.terminate()
        p.wait()


print("analyst key:", probe("/home/ec2-user/.ssh/ibkr_analyst_ed25519", "ibkr-ro"))
