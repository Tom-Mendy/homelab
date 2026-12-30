"""Only advertise a linked T3 server after its relay is reachable."""
import json
from pathlib import Path
import socket
import subprocess
import sys

home = Path.home()
with socket.create_connection(("127.0.0.1", 2222), timeout=2):
    pass
if socket.gethostname() in {"t3code-0", "t3code-1"} or (
    home / ".t3/userdata/secrets/cloud-cli-desired-link.bin"
).exists():
    result = subprocess.run(
        [home / ".local/bin/t3", "connect", "status", "--json"],
        capture_output=True, timeout=20, check=True,
    )
    if json.loads(result.stdout)["reachability"]["status"] != "reachable":
        sys.exit("T3 Connect tunnel is offline")
