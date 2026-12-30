"""Restrict the dispatcher SSH key to the CLI operations used by automation."""
import os
import shlex
import sys

from projects import registered_path

args = shlex.split(os.environ.get("SSH_ORIGINAL_COMMAND", ""))
match args:
    case ["t3-project-path", url]:
        print(registered_path(url))
        sys.exit(0)
    case ["t3", "thread", ("list" | "show" | "start" | "send"), *_]:
        pass
    case ["t3", "usage", "limits"]:
        pass
    case ["git", "-C", _, operation, *_] if operation in {
        "remote", "fetch", "rev-parse", "for-each-ref", "ls-remote",
        "check-ref-format", "status", "merge-base", "push",
    }:
        pass
    case _:
        sys.exit("Unsupported dispatcher command")
os.execvp(args[0], args)
