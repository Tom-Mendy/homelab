"""Translate persisted PR owners before the new dispatcher takes its lock."""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil


def migrate(path: Path):
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not path.exists():
            return
        data = json.loads(path.read_text())
        changed = False
        for project in data["projects"].values():
            for record in project["pulls"].values():
                host = record.get("server") or ""
                match = re.fullmatch(r"t3code-worker-(\d+)\.t3code-worker", host)
                if host == "t3code" or match:
                    index = int(match[1]) + 1 if match else 0
                    record["server"] = f"t3code-{index}.t3code-pods"
                    changed = True
        if changed:
            backup = path.with_suffix(".before-statefulset.json")
            if not backup.exists():
                shutil.copyfile(path, backup)
            temporary = path.with_suffix(".migrating")
            with temporary.open("w") as stream:
                json.dump(data, stream)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)


if __name__ == "__main__":
    migrate(Path("/pool/state.json"))
