"""Register configured GitHub repositories with this T3 server."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import tomllib

ROOT = Path.home() / "Projects"
INDEX = Path("/tmp/t3-projects.json")


def repository(url):
    match = re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
        r"([\w-]+)/([\w.-]+?)(?:\.git)?/?", url, re.ASCII,
    )
    if not match or match[2] in {".", ".."}:
        raise ValueError("Invalid GitHub URL")
    return f"{match[1]}/{match[2]}".lower()


def registered_path(url):
    return json.loads(INDEX.read_text())[repository(url)]


def checkout(url, remote):
    key = repository(url)
    destination = ROOT / key.split("/")[1]
    matches = []
    for path in ROOT.iterdir():
        if path.is_symlink() or not (path / ".git").is_dir():
            continue
        result = subprocess.run(
            ["git", "-C", path, "remote", "get-url", remote],
            capture_output=True, text=True, timeout=10,
        )
        try:
            if result.returncode == 0 and repository(result.stdout.strip()) == key:
                matches.append(path)
        except ValueError:
            continue
    if destination in matches:
        return destination
    if len(matches) == 1:
        return matches[0]
    if matches or destination.exists():
        raise ValueError(f"Ambiguous or conflicting checkout for {key}")
    with tempfile.TemporaryDirectory(dir=ROOT.parent) as stage:
        target = Path(stage) / "repo"
        clone = ["git", "clone", "--origin", remote, "--single-branch", "--"]
        if url.startswith("https://"):
            subprocess.run(["gh", "auth", "setup-git", "--hostname", "github.com"], check=True)
        if subprocess.run([*clone, url, target], timeout=300).returncode:
            subprocess.run(["gh", "auth", "setup-git", "--hostname", "github.com"], check=True)
            target = Path(stage) / "fallback"
            subprocess.run([*clone, f"https://github.com/{key}.git", target], timeout=300, check=True)
        target.rename(destination)
    return destination


def register(path):
    if subprocess.run(
        ["t3", "thread", "list", "--project", path, "--json"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
    ).returncode:
        subprocess.run(["t3", "project", "add", path], timeout=30, check=True)


def main():
    os.umask(0o077)
    ROOT.mkdir(parents=True, exist_ok=True)
    config = tomllib.loads(Path(__file__).with_name("automation.toml").read_text())
    pending = config["projects"].copy()
    index = {}
    INDEX.unlink(missing_ok=True)
    while pending:
        for project in pending.copy():
            try:
                url = project["git_url"]
                path = checkout(url, project.get("remote", "origin"))
                register(path)
                index[repository(url)] = str(path)
                temporary = INDEX.with_suffix(".tmp")
                temporary.write_text(json.dumps(index))
                temporary.replace(INDEX)
                pending.remove(project)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                print(f"Project {project['name']} not ready: {error}")
        if pending:
            time.sleep(30)


if __name__ == "__main__":
    main()
