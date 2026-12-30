"""Register GitHub and Forgejo repositories with this T3 server."""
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


def parse_url(url):
    match = re.fullmatch(
        r"(?:https://|ssh://git@)(github\.com|forgejo\.tom-mendy\.com)/"
        r"([\w-]+)/([\w.-]+?)(?:\.git)?/?",
        re.sub(r"^git@([^:]+):", r"ssh://git@\1/", url),
        re.ASCII,
    )
    if not match or match[3] in {".", ".."}:
        raise ValueError("Invalid project Git URL")
    return match.groups()


def repository(url):
    return "/".join(parse_url(url)).lower()


def registered_path(url):
    return json.loads(INDEX.read_text())[repository(url)]


def checkout(url, remote):
    key = repository(url)
    host, owner, name = parse_url(url)
    destination = ROOT / name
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
        clone = ["git", "clone", "--origin", remote, "--"]
        if host == "github.com" and url.startswith("https://"):
            subprocess.run(["gh", "auth", "setup-git", "--hostname", "github.com"], check=True)
        result = subprocess.run([*clone, url, target], timeout=300)
        if result.returncode:
            if host != "github.com" or url.startswith("https://"):
                result.check_returncode()
            subprocess.run(["gh", "auth", "setup-git", "--hostname", "github.com"], check=True)
            target = Path(stage) / "fallback"
            subprocess.run([*clone, f"https://github.com/{owner}/{name}.git", target], timeout=300, check=True)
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
    catalog = tomllib.loads(Path(__file__).with_name("projects.toml").read_text())
    pending = {repository(p["git_url"]): p for p in config["projects"]}
    for url in catalog["repositories"]:
        pending.setdefault(repository(url), {"git_url": url})
    index = {}
    INDEX.unlink(missing_ok=True)
    while pending:
        for key, project in pending.copy().items():
            try:
                url = project["git_url"]
                path = checkout(url, project.get("remote", "origin"))
                register(path)
                index[key] = str(path)
                temporary = INDEX.with_suffix(".tmp")
                temporary.write_text(json.dumps(index))
                temporary.replace(INDEX)
                del pending[key]
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                print(f"Project {key} not ready: {error}")
        if pending:
            time.sleep(30)


if __name__ == "__main__":
    main()
