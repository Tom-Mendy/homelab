"""Initialize the dispatcher once after the old single-pod dispatcher exits."""
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time

HOME = Path("/home/coder")
POOL = Path("/pool")
SEED = POOL / "seed"
SSH = HOME / ".ssh"


def initialize():
    temporary = POOL / "initializing"
    if temporary.exists():
        shutil.rmtree(temporary)
    temporary.mkdir()
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", temporary / "client"], check=True)
    for name in (".ssh/id_ed25519", ".ssh/known_hosts", ".config/gh/hosts.yml"):
        target = temporary / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HOME / name, target)
    for pattern in (
        ".config/antigravity/credential-user-scope",
        ".t3/userdata/providers/antigravity/*/antigravity-acp/antigravity-oauth-token",
        ".t3/userdata/providers/antigravity/*/config/config.json",
    ):
        for source in HOME.glob(pattern):
            target = temporary / source.relative_to(HOME)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    link = Path("/legacy/connect-worker-0")
    if link.is_dir():
        shutil.copytree(link, temporary / "connect-worker-0")
    legacy = Path("/legacy/state.json")
    if legacy.exists() and not (POOL / "state.json").exists():
        shutil.copyfile(legacy, POOL / "state.tmp")
        (POOL / "state.tmp").replace(POOL / "state.json")
    temporary.rename(SEED)


def main():
    os.umask(0o077)
    pod = socket.gethostname()
    secondary = pod.startswith("t3code-worker-")
    host = f"{pod}.t3code-worker" if secondary else "t3code"
    if not secondary and not SEED.exists():
        initialize()
    while not SEED.is_dir():
        time.sleep(3)
    if secondary:
        for name in (".ssh", ".config", ".gemini", ".t3"):
            root = SEED / name
            for source in root.rglob("*"):
                target = HOME / source.relative_to(SEED)
                if source.is_file() and not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, target)
    link = SEED / "connect-worker-0"
    userdata = HOME / ".t3/userdata"
    if pod == "t3code-worker-0" and link.is_dir() and not (userdata / "environment-id").exists():
        shutil.copytree(link, userdata, dirs_exist_ok=True)
    SSH.mkdir(exist_ok=True)
    # Each pod publishes its SSH host key before becoming a Service endpoint.
    hosts = POOL / "hosts"
    hosts.mkdir(exist_ok=True)
    key = SSH / "pool_host"
    if not key.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
    temporary = hosts / f"{host}.tmp"
    temporary.write_text(f"[{host}]:2222 {key.with_suffix('.pub').read_text()}")
    temporary.replace(hosts / host)
    shutil.copyfile(SEED / "client.pub", SSH / "pool_authorized_keys")


if __name__ == "__main__":
    main()
